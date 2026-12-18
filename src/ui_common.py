"""풍뎅이 공통 디자인: 색, 글꼴, 카드, 로그창, 입력칸 도우미."""
import json
import math
import os
import sys
import tkinter as tk
from pathlib import Path
from tkinter import font as tkfont
from tkinter import ttk

APP_DIR = Path(__file__).resolve().parent.parent    # 소스코드 폴더의 바로 위 (Clone 폴더, 또는 배포용의 풍뎅이_데이터)
SETTINGS = APP_DIR / "예매도우미_설정.json"
SHARE = APP_DIR / "공유설정"          # 다른 컴퓨터와 나누는 설정 (컴퓨터마다 파일 하나, GitHub로 동기화)
PRIVATE = {"phone", "login_id", "login_pw", "login_pw_enc", "save_login", "last_tab", "tg_asked"}    # 이 PC에만 두는 값
DESKTOP = Path(os.path.expanduser("~")) / "Desktop"

# ---- 색: 풍뎅이 테마 (크림 바탕 · 구운 캐러멜 브라운 · 볼터치 핑크) ----
# 2026-12-14 깅이 님: 치이카와의 풍뎅이처럼 따뜻한 브라운·크림·연분홍을, 고급스럽고 오래 써도 질리지 않게.
# 색은 여기서만 정한다. 화면 코드에는 색 글자를 직접 쓰지 말고 이 이름을 쓴다.
BG = "#F3ECE2"          # 내용 배경 (따뜻한 크림)
CARD = "#FFFFFF"        # 카드
WELL = "#F8F2EA"        # 카드 안 오목한 칸 (기록창 등)
BORDER = "#D9CBB9"      # 카드 테두리
LINE = "#E8DDCF"        # 카드 안 얇은 구분선
TEXT = "#17120E"        # 글자 (에스프레소)
SUB = "#3A2F27"         # 설명 글자
MUTED = "#6B5D51"       # 더 흐린 글자
ACCENT = "#84633F"      # 주 버튼·선택 (구운 캐러멜)
ACCENT_HOVER = "#957250"
ACCENT_SOFT = "#F0E3D2"  # 연한 캐러멜 바탕 (칩·진행 중 표시)
ACCENT_MID = "#D9BE9C"
CHIP_LINE = "#CDB89F"   # 칩(날짜·시간 칸) 테두리   # 고른 칩 (지금 열린 것 말고)
BLUSH = "#F0AFBB"       # 볼터치 핑크 (포인트로 조금만)
BLUSH_SOFT = "#FCEDEF"
SIDEBAR = "#2B231C"     # 왼쪽 메뉴 (진한 에스프레소)
SIDE_TITLE = "#F6EEE4"
SIDE_TXT = "#D6CABD"
SIDE_DIM = "#B3A596"
SIDE_ACTIVE = "#43372C"
SIDE_HOVER = "#362C23"
SIDE_LINE = "#3A3027"
OK = "#2C6E43"
OK_SOFT = "#E8F2EA"
WARN = "#8A5410"
WARN_SOFT = "#FBF0DD"
ERR = "#A8322B"
ERR_SOFT = "#FBE9E6"
SAT = "#4F6EA3"         # 달력 토요일 (일요일은 ERR)
LOG_BG = WELL
LOG_FG = "#17120E"

FONT = "맑은 고딕"       # 본문 글꼴 (Pretendard가 있으면 그것)
FONT_MED = None         # 중간 굵기 글꼴 이름 (없으면 FONT)
FONT_SEMI = None        # 제목용 세미볼드 글꼴 이름 (없으면 FONT 굵게)
NUM_FONT = None         # 시계 숫자용 (숫자 폭이 같은 글꼴)
DESIGN = Path(__file__).resolve().parent / "디자인"
SV_SHEET_SHA = "53ed58af7368a9ef6727997a8b4ca22b480611ba65e3a25e7bf4c69fe7567d27"   # sv_ttk 2.5~2.6 원본 그림
SCALE = 1.0             # 화면 배율 (100% = 1.0). setup_style에서 정한다


def load_fonts():
    """디자인/글꼴 의 Pretendard를 이 프로그램 안에서만 쓰게 등록한다 (PC에 설치하지 않음, 끄면 사라짐)."""
    if sys.platform != "win32":
        return
    import ctypes
    for f in sorted((DESIGN / "글꼴").glob("*.otf")):
        try:
            ctypes.windll.gdi32.AddFontResourceExW(str(f), 0x10, 0)     # FR_PRIVATE
        except Exception:
            pass


def pick_font(root):
    global FONT, FONT_MED, FONT_SEMI, NUM_FONT
    fams = set(tkfont.families(root))
    for f in ("Pretendard", "Pretendard Variable", "Noto Sans KR", "맑은 고딕", "Malgun Gothic"):
        if f in fams:
            FONT = f
            break
    if FONT == "Pretendard":
        FONT_MED = "Pretendard Medium" if "Pretendard Medium" in fams else None
        FONT_SEMI = "Pretendard SemiBold" if "Pretendard SemiBold" in fams else None
    NUM_FONT = next((f for f in ("Segoe UI Semibold",) if f in fams), None)
    return FONT


def font(size, weight="normal"):
    """글꼴 묶음. weight: normal · medium · semibold · bold"""
    if weight == "semibold":
        return (FONT_SEMI, size) if FONT_SEMI else (FONT, size, "bold")
    if weight == "medium":
        return (FONT_MED or FONT, size)
    if weight == "bold":
        return (FONT, size, "bold")
    return (FONT, size)


def px(n):
    """100% 화면 기준 픽셀 → 지금 화면 배율에 맞춘 픽셀."""
    return max(1, round(n * SCALE))


def is_private(key):
    return key in PRIVATE or key.endswith(("_dir", "_id", "_pw", "_pw_enc")) or key.startswith("screen_fps")


def public(v):
    """개인정보(아이디·비밀번호·전화번호·폴더 경로)를 뺀 설정."""
    if isinstance(v, dict):
        return {k: public(x) for k, x in v.items() if not is_private(str(k))}
    if isinstance(v, (list, tuple)):
        return [public(x) for x in v]
    return v


def merge_shared(mine, new):
    """받은 설정을 합친다. 이 PC에만 있는 개인 값은 그대로 둔다."""
    out = {k: v for k, v in mine.items() if is_private(str(k))}
    for k, v in new.items():
        out[k] = merge_shared(mine[k], v) if isinstance(v, dict) and isinstance(mine.get(k), dict) else v
    return out


def my_share():
    import platform
    import re
    return SHARE / (re.sub(r"[^\w.-]", "_", platform.node() or "pc") + ".json")


def read_share(p):
    try:
        d = json.loads(p.read_text(encoding="utf-8"))
        return float(d["saved_at"]), d["settings"]
    except Exception:
        return 0.0, None


def read_share_times(p):
    """(설정, 항목별 바꾼 시각). 항목별 시각이 없는 옛 파일은 모든 항목을 saved_at으로 본다."""
    t, st = read_share(p)
    if st is None:
        return None, {}
    try:
        kt = json.loads(p.read_text(encoding="utf-8")).get("key_times") or {}
    except Exception:
        kt = {}
    return st, {k: float(kt.get(k, t)) for k in st}


def write_share(st, kt):
    SHARE.mkdir(exist_ok=True)
    my_share().write_text(json.dumps({"saved_at": max(kt.values(), default=0.0), "settings": st, "key_times": kt},
                                     ensure_ascii=False, indent=1), encoding="utf-8", newline="\n")


def export_shared(d):
    """내 설정을 공유 파일로. 내용이 바뀐 때만 쓴다.
    2026-12-18: 예전엔 파일 하나에 시각 하나라, 집 PC가 네이버 값 하나만 바꿔 저장해도 그 시각으로
    옛 CGV 설정까지 '더 새 것'이 돼 회사 PC의 CGV 설정을 덮었다. 이제 항목(cgv_form, 네이버 값 …)마다
    실제로 바뀐 시각을 따로 적는다."""
    import time
    if not (APP_DIR / ".git").exists():
        return
    pub = json.loads(json.dumps(public(d)))
    old, old_kt = read_share_times(my_share())
    if old == pub:
        return
    now = time.time()
    old = old or {}
    write_share(pub, {k: (old_kt[k] if k in old and old[k] == v else now) for k, v in pub.items()})


def running_shares():
    """다른 PC가 켜 둔 동안 logs/<PC> 브랜치에 올린 공유 설정 (실행기가 켤 때 받아 둔 것). 끄기 전이라 main엔 아직 없는 값."""
    d = APP_DIR / ".git" / "공유설정_실행중"
    return [p for p in d.glob("*.json") if p.name != my_share().name] if d.is_dir() else []


def import_shared(d):
    """다른 컴퓨터가 더 나중에 바꾼 설정 항목이 있으면 그 항목만 받는다. (받은 설정, 어느 컴퓨터들, 항목별 시각) 또는 None"""
    import shutil
    mine, mine_kt = read_share_times(my_share())
    mine_t = read_share(my_share())[0]
    best = {}           # 항목 → (시각, 값, 어디서)
    for p in [p for p in SHARE.glob("*.json") if p != my_share()] + running_shares():
        st, kt = read_share_times(p)
        for k, v in (st or {}).items():
            if kt[k] > best.get(k, (0.0,))[0]:
                best[k] = (kt[k], v, p.stem)
    take = {k: b for k, b in best.items() if b[0] > mine_kt.get(k, mine_t)}
    if not take:
        return None
    if SETTINGS.exists():
        shutil.copy(SETTINGS, SETTINGS.with_name("예매도우미_설정_백업.json"))
    kt = dict(mine_kt)
    kt.update({k: b[0] for k, b in take.items()})
    out = dict(d)          # 안 받은 항목은 이 PC 값 그대로
    for k, b in take.items():
        out[k] = merge_shared(d[k], b[1]) if isinstance(b[1], dict) and isinstance(d.get(k), dict) else b[1]
    return out, sorted({b[2] for b in take.values()}), kt


def work_dir(name):
    """작업 폴더 기본 위치: 풍뎅이 폴더 안. 예전처럼 바탕화면에만 있으면 그걸 계속 쓴다."""
    new, old = APP_DIR / name, DESKTOP / name
    return str(old if not new.exists() and old.exists() else new)


def load_settings():
    dirs = {
        "popcon_dir": work_dir("팝콘d플레이"),
        "naver_dir": work_dir("네이버예약"),
        "cgv_dir": work_dir("cgv자동"),
        "rec_dir": work_dir("크롬녹화기"),
        "mega_dir": work_dir("메가박스"),
    }
    d = dict(dirs)
    try:
        d.update(json.loads(SETTINGS.read_text(encoding="utf-8")))
    except Exception:
        pass
    for k, v in dirs.items():       # 저장된 폴더가 사라졌으면(풍뎅이 폴더로 옮긴 경우 등) 기본 위치를 쓴다
        if not (d.get(k) and Path(str(d[k])).is_dir()) and Path(v).is_dir():
            d[k] = v
    if any([d.pop(k, None) is not None for k in ("naver_id", "naver_pw_enc")]):      # 없앤 기능의 저장값은 지운다
        save_settings(d)
    try:
        got = import_shared(d)
        if got:
            d = got[0]
            SETTINGS.write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")
            pub = json.loads(json.dumps(public(d)))
            kt, t0 = got[2], read_share(my_share())[0]
            write_share(pub, {k: kt.get(k, t0) for k in pub})
    except Exception:
        pass            # 공유 설정에 문제가 있어도 이 PC 설정으로 켠다
    return d


def save_settings(d):
    try:
        SETTINGS.write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")
        export_shared(d)
    except OSError:
        pass


def calm_wheel(root):
    """2026-12-18 깅이: CGV 상영관을 고른 뒤 화면을 휠로 내리면 상영관이 바뀌었다.
    윈도우 Tk는 휠을 '포커스가 있는 칸'에 보내고, 고르는 칸(Combobox)·숫자 칸(Spinbox)은 휠로 값을 바꾼다.
    → 고르는 칸·숫자 칸은 휠로 값이 안 바뀌게(휠은 화면 스크롤로만), 빈 곳을 누르면 칸에서 포커스를 뺀다."""
    for cls in ("TCombobox", "TSpinbox", "Spinbox"):
        for ev in ("<MouseWheel>", "<Button-4>", "<Button-5>"):
            try:
                root.bind_class(cls, ev, lambda e: None)
            except tk.TclError:
                pass

    def click(e):
        try:
            if e.widget.winfo_class() not in ("TEntry", "Entry", "TCombobox", "TSpinbox", "Spinbox", "Text", "Listbox"):
                e.widget.winfo_toplevel().focus_set()
        except Exception:
            pass
    root.bind_all("<Button-1>", click, add="+")


def setup_style(root):
    """sv_ttk(윈도우11 느낌) 위에 풍뎅이 색·글꼴을 입힌다."""
    global SCALE
    try:
        root.iconbitmap(default=str(APP_DIR / "icon.ico"))   # 모든 창의 아이콘
    except tk.TclError:
        pass
    load_fonts()
    calm_wheel(root)
    try:
        import sv_ttk
        sv_ttk.set_theme("light", root)
        # sv_ttk는 테마가 바뀐 '뒤에' 전체 색(tk_setPalette)을 다시 칠한다.
        # 화면을 만들기 전에 그 처리를 끝내 두지 않으면 사이드바 같은 직접 칠한 색이 덮어써진다.
        root.update()
        root.unbind_class(root.winfo_class(), "<<ThemeChanged>>")
        warm_theme(root, sv_ttk)
    except Exception:
        pass
    try:
        SCALE = max(1.0, float(root.tk.call("tk", "scaling")) * 72 / 96)
    except Exception:
        SCALE = 1.0
    f = pick_font(root)
    st = ttk.Style(root)
    for name in ("TkDefaultFont", "TkTextFont", "TkMenuFont", "TkHeadingFont", "TkTooltipFont", "TkSmallCaptionFont",
                 "TkCaptionFont", "SunValleyBodyFont", "SunValleyCaptionFont"):
        try:
            tkfont.nametofont(name, root).configure(family=f, size=9 if "Caption" in name else 10)
        except Exception:
            pass
    root.tk_setPalette(background=CARD, foreground=TEXT, highlightColor=ACCENT, selectBackground=ACCENT_MID,
                       selectForeground=TEXT, activeBackground=ACCENT_SOFT, activeForeground=TEXT,
                       insertBackground=TEXT, troughColor=LINE, disabledForeground=MUTED)
    root.option_add("*TCombobox*Listbox.background", CARD)
    root.option_add("*TCombobox*Listbox.foreground", TEXT)
    root.option_add("*TCombobox*Listbox.selectBackground", ACCENT_SOFT)
    root.option_add("*TCombobox*Listbox.selectForeground", TEXT)
    root.option_add("*TCombobox*Listbox.font", font(10))
    st.configure(".", font=font(10), background=CARD, foreground=TEXT, selectbackground=ACCENT_MID,
                 selectforeground=TEXT, insertcolor=TEXT, focuscolor=ACCENT)
    st.map(".", foreground=[("disabled", MUTED)])
    st.configure("Panel.TFrame", background=CARD)
    st.configure("Bg.TFrame", background=BG)
    st.configure("Card.TLabel", background=CARD, foreground=TEXT)
    st.configure("CardSub.TLabel", background=CARD, foreground=SUB, font=font(9))
    st.configure("CardTitle.TLabel", background=CARD, foreground=TEXT, font=font(12, "semibold"))
    st.configure("Title.TLabel", background=BG, foreground=TEXT, font=font(19, "semibold"))
    st.configure("Sub.TLabel", background=BG, foreground=SUB, font=font(10))
    st.configure("Card.TCheckbutton", background=CARD, foreground=TEXT)
    st.configure("TCheckbutton", foreground=TEXT)
    st.configure("Big.TLabel", background=CARD, foreground=TEXT,
                 font=(NUM_FONT, 24) if NUM_FONT else font(24, "semibold"))
    st.configure("TButton", padding=(10, 4, 10, 5))
    st.configure("Accent.TButton", font=font(10, "semibold"), padding=(10, 4, 10, 5))
    st.map("Accent.TButton", foreground=[("pressed", "#EFE4D6"), ("disabled", "#4A3B2E")])
    st.map("TButton", foreground=[("disabled", MUTED), ("pressed", SUB), ("active", TEXT)])
    for name in ("TEntry", "TCombobox", "TSpinbox"):
        st.configure(name, foreground=TEXT)
        st.map(name, foreground=[("disabled", MUTED), ("pressed", TEXT), ("active", TEXT)])
    return st


def warm_theme(root, sv_ttk):
    """sv_ttk의 파란 버튼·체크칸 그림을 풍뎅이 색 그림(디자인/sv_ttk_풍뎅이.png)으로 바꾼다.
    sv_ttk 그림이 바뀐 버전이면(해시가 다르면) 손대지 않는다 → 시험도구/디자인_색입히기.py 로 다시 만들기."""
    import hashlib
    theme = Path(sv_ttk.__file__).with_name("theme")
    warm = DESIGN / "sv_ttk_풍뎅이.png"
    try:
        if not warm.exists() or hashlib.sha256((theme / "spritesheet_light.png").read_bytes()).hexdigest() != SV_SHEET_SHA:
            return False
        root.tk.call("source", str(theme / "sprites_light.tcl"))        # ::spriteinfo = 밝은 테마 그림 위치
        root.tk.call("image", "create", "photo", "pd_warm_sheet", "-file", str(warm), "-format", "png")
        root.tk.eval("""
            foreach {name x y w h} $::spriteinfo {
                if {[info exists ::ttk::theme::sv_light::I($name)]} {
                    $::ttk::theme::sv_light::I($name) copy pd_warm_sheet -from $x $y [expr {$x+$w}] [expr {$y+$h}] \
                        -compositingrule set
                }
            }
            image delete pd_warm_sheet
        """)
        return True
    except Exception:
        return False


def bg_of(w):
    """위젯의 바탕색 (둥근 모서리 바깥을 같은 색으로 칠하려고)."""
    try:
        return w.cget("background")
    except tk.TclError:
        pass
    try:
        return ttk.Style(w).lookup(w.cget("style") or w.winfo_class(), "background") or BG
    except tk.TclError:
        return BG


_CORNERS = {}


def _corners(master, r, fill, border, bg, bw=1):
    """둥근 모서리 그림 4장 (왼위·오른위·왼아래·오른아래). 가장자리를 부드럽게(안티에일리어싱) 미리 섞어 둔다."""
    key = (r, fill, border, bg, bw)
    if key in _CORNERS:
        return _CORNERS[key]

    def rgb(h):
        h = h.lstrip("#") if h.startswith("#") else "%02x%02x%02x" % tuple(v // 257 for v in master.winfo_rgb(h))
        return [int(h[i:i + 2], 16) for i in (0, 2, 4)]
    cf, cb, cg = rgb(fill), rgb(border), rgb(bg)
    ss = 4
    rows = []
    for y in range(r):
        row = []
        for x in range(r):
            o = i = 0
            for sy in range(ss):
                for sx in range(ss):
                    d = math.hypot(r - (x + (sx + .5) / ss), r - (y + (sy + .5) / ss))
                    o += d <= r
                    i += d <= r - bw
            o, i = o / ss / ss, i / ss / ss
            row.append("#%02x%02x%02x" % tuple(round(g * (1 - o) + b * (o - i) + f * i) for f, b, g in zip(cf, cb, cg)))
        rows.append(row)
    imgs = []
    for flip_x, flip_y in ((False, False), (True, False), (False, True), (True, True)):
        rr = rows[::-1] if flip_y else rows
        rr = [row[::-1] for row in rr] if flip_x else rr
        img = tk.PhotoImage(master=master, width=r, height=r)
        img.put(" ".join("{" + " ".join(row) + "}" for row in rr))
        imgs.append(img)
    _CORNERS[key] = imgs
    return imgs


def round_rect(cv, x, y, w, h, r, fill, bg, border=None, tag="rr"):
    """캔버스에 부드러운 둥근 사각형을 그린다 (테두리 1픽셀은 border 색)."""
    cv.delete(tag)
    if w <= 0 or h <= 0:
        return
    r = max(0, min(int(r), w // 2, h // 2))
    border = border or fill

    def rect(x1, y1, x2, y2, c):
        cv.create_rectangle(x1, y1, x2, y2, fill=c, outline="", width=0, tags=tag)
    if border == fill:
        rect(x + r, y, x + w - r, y + h, fill)
        rect(x, y + r, x + w, y + h - r, fill)
    else:
        rect(x + r, y + 1, x + w - r, y + h - 1, fill)
        rect(x + 1, y + r, x + w - 1, y + h - r, fill)
        rect(x + r, y, x + w - r, y + 1, border)
        rect(x + r, y + h - 1, x + w - r, y + h, border)
        rect(x, y + r, x + 1, y + h - r, border)
        rect(x + w - 1, y + r, x + w, y + h - r, border)
    if r:
        nw, ne, sw, se = _corners(cv, r, fill, border, bg)
        for img, (cx, cy) in ((nw, (x, y)), (ne, (x + w - r, y)), (sw, (x, y + h - r)), (se, (x + w - r, y + h - r))):
            cv.create_image(cx, cy, image=img, anchor="nw", tags=tag)


def round_inset(r):
    """둥근 사각형 안에 네모난 위젯을 넣을 때 띄울 거리 (모서리가 테두리를 덮지 않게)."""
    return max(1, math.ceil(r - (r - 1.5) / math.sqrt(2)))


def round_back(outer, fill, border, r, back):
    """outer 프레임 뒤에 꽉 차는 둥근 사각형 캔버스를 깐다 (크기가 바뀌면 다시 그림)."""
    cv = tk.Canvas(outer, background=back, highlightthickness=0, bd=0)
    cv.place(x=0, y=0, relwidth=1, relheight=1)
    cv.bind("<Configure>", lambda e: round_rect(cv, 0, 0, e.width, e.height, r, fill, back, border))
    return cv


class Card(ttk.Frame):
    """흰 바탕 + 얇은 테두리의 둥근 카드. title/sub 를 주면 머리글을 붙인다."""

    def __init__(self, master, title=None, sub=None, pad=16):
        self.back = bg_of(master)
        outer = tk.Frame(master, background=self.back, bd=0, highlightthickness=0)
        self.radius = px(12)
        round_back(outer, CARD, BORDER, self.radius, self.back)
        super().__init__(outer, style="Panel.TFrame", padding=pad)
        inset = round_inset(self.radius)
        super().pack(fill="both", expand=True, padx=inset, pady=inset)
        self.outer = outer
        if title:
            ttk.Label(self, text=title, style="CardTitle.TLabel").pack(anchor="w")
        if sub:
            ttk.Label(self, text=sub, style="CardSub.TLabel", wraplength=900, justify="left").pack(anchor="w", pady=(3, 8))
        elif title:
            tk.Frame(self, height=px(4), background=CARD).pack(fill="x")

    # 바깥 테두리 프레임을 배치한다
    def pack(self, **kw):
        self.outer.pack(**kw)
        return self

    def grid(self, **kw):
        self.outer.grid(**kw)
        return self


class Well(tk.Frame):
    """카드 안의 오목한 크림색 칸 (둥근 모서리). 안에 넣을 위젯은 .inner 에."""

    def __init__(self, master, r=10):
        back = bg_of(master)
        super().__init__(master, background=back)
        r = px(r)
        round_back(self, WELL, BORDER, r, back)
        self.inner = tk.Frame(self, background=WELL)
        self.inner.pack(fill="both", expand=True, padx=round_inset(r), pady=round_inset(r))


class LogBox(Well):
    """기록창: 오목한 크림색 칸 (글자는 고정폭)."""

    def __init__(self, master, height=12):
        super().__init__(master)
        box = self.inner
        self.text = tk.Text(box, height=height, background=LOG_BG, foreground=LOG_FG, insertbackground=LOG_FG,
                            relief="flat", bd=0, padx=10, pady=6, font=("Consolas", 10), wrap="word",
                            state="disabled", highlightthickness=0, selectbackground=ACCENT_MID,
                            selectforeground=TEXT)
        sb = ttk.Scrollbar(box, command=self.text.yview)
        self.text.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        self.text.pack(side="left", fill="both", expand=True)
        for tag, color in (("ok", OK), ("warn", WARN), ("err", ERR), ("dim", MUTED), ("hi", ACCENT)):
            self.text.tag_configure(tag, foreground=color)

    def add(self, msg):
        tag = ()
        if any(k in msg for k in ("✅", "예매 가능", "🔔", "성공", "완료", "열었어요", "보냈어요")):
            tag = ("ok",)
        elif any(k in msg for k in ("실패", "오류", "멈췄", "⚠", "못 ")):
            tag = ("warn",)
        elif "매진" in msg:
            tag = ("dim",)
        self.text.configure(state="normal")
        self.text.insert("end", msg + "\n", tag)
        if int(self.text.index("end-1c").split(".")[0]) > 3000:
            self.text.delete("1.0", "1000.0")
        self.text.see("end")
        self.text.configure(state="disabled")

    def clear(self):
        self.text.configure(state="normal")
        self.text.delete("1.0", "end")
        self.text.configure(state="disabled")


class StatusLine(ttk.Label):
    """기록창 대신 마지막 상태 한 줄만. (전체 기록은 파일에 저장된다)"""

    def __init__(self, master, style="CardSub.TLabel", width=230):
        super().__init__(master, style=style, wraplength=width, justify="left")

    def add(self, msg):
        self.configure(text=msg.strip().splitlines()[0][:160] if msg.strip() else "")


class FitPicture(tk.Label):
    """빈자리에 맞춰 그림을 넣는다. 디자인/<폴더>/<가로 픽셀>.png 중 above 아래 ~ below 위(없으면 box 끝)에
    들어가는 가장 큰 것을 골라 가운데 놓고, 자리가 모자라면 숨긴다. (tk는 PNG를 부드럽게 줄이지 못해 크기별로
    미리 만들어 둠: 시험도구/네이버_짤_크기별로.py) place로 얹어서 다른 칸 배치는 바뀌지 않는다."""

    def __init__(self, box, folder, above, below=None, pad=16, gap=14, bg=CARD):
        super().__init__(box, background=bg, bd=0, highlightthickness=0)
        self.box, self.above, self.below = box, above, below
        self.pad, self.gap = px(pad), px(gap)
        self.folder = DESIGN / folder
        self.sizes = sorted(int(p.stem) for p in self.folder.glob("*.png") if p.stem.isdigit())
        self.imgs, self.shown, self.on = {}, None, True
        if self.sizes:
            self.ratio = self.load(self.sizes[0]).height() / self.sizes[0]
            for w in (box, above, below):
                if w is not None:
                    w.bind("<Configure>", lambda e: self.after_idle(self.fit), add="+")

    def load(self, w):
        if w not in self.imgs:
            self.imgs[w] = tk.PhotoImage(master=self, file=str(self.folder / f"{w}.png"))
        return self.imgs[w]

    def show(self, on):
        self.on = on
        self.fit()

    def fit(self):
        if not self.winfo_exists() or not self.sizes:
            return
        top = self.above.winfo_y() + self.above.winfo_height() + self.gap
        bottom = (self.below.winfo_y() if self.below is not None else self.box.winfo_height()) - self.gap
        room_w = self.box.winfo_width() - 2 * self.pad
        room_h = bottom - top
        fits = [w for w in self.sizes if w <= room_w and round(w * self.ratio) <= room_h]
        if not (self.on and fits):
            if self.shown is not None:
                self.place_forget()
                self.shown = None
            return
        w = fits[-1]
        h = round(w * self.ratio)
        spot = (w, self.pad + (room_w - w) // 2, top + (room_h - h) // 2)
        if spot != self.shown:
            self.configure(image=self.load(w))
            self.place(x=spot[1], y=spot[2])
            self.shown = spot


class ScrollArea(ttk.Frame):
    """세로 스크롤 영역. 안쪽은 .inner (내용이 다 보이면 스크롤 막대는 숨긴다)"""

    def __init__(self, master):
        super().__init__(master, style="Bg.TFrame")
        self.canvas = tk.Canvas(self, background=BG, highlightthickness=0, bd=0)
        self.sb = ttk.Scrollbar(self, command=self.canvas.yview)
        self.canvas.configure(yscrollcommand=self.sb.set)
        self.sb_on = False
        self.canvas.pack(side="left", fill="both", expand=True)
        self.inner = ttk.Frame(self.canvas, style="Bg.TFrame")
        win = self.canvas.create_window((0, 0), window=self.inner, anchor="nw")
        self.inner.bind("<Configure>", lambda e: (self.canvas.configure(scrollregion=self.canvas.bbox("all")),
                                                  self.fit()))
        self.canvas.bind("<Configure>", lambda e: (self.canvas.itemconfigure(win, width=e.width), self.fit()))
        self.bind("<Enter>", lambda e: self.canvas.bind_all("<MouseWheel>", self.wheel))
        self.bind("<Leave>", lambda e: self.canvas.unbind_all("<MouseWheel>"))

    def fit(self):
        """내용이 칸보다 길 때만 스크롤 막대를 보인다. (조금 넘칠 때 켰다 껐다 하지 않게 여유를 둔다)"""
        need, have = self.inner.winfo_reqheight(), self.canvas.winfo_height()
        if have <= 1:
            return
        if not self.sb_on and need > have:
            self.sb_on = True
            self.sb.pack(side="right", fill="y", before=self.canvas)
        elif self.sb_on and need < have - px(40):
            self.sb_on = False
            self.sb.pack_forget()
            self.canvas.yview_moveto(0)

    def wheel(self, e):
        if self.inner.winfo_height() > self.canvas.winfo_height():
            self.canvas.yview_scroll(int(-e.delta / 120), "units")


def field(parent, row, label, var, width=12, hint=None, col=0):
    """카드 안 '라벨 + 입력칸 (+ 회색 설명)' 한 줄."""
    ttk.Label(parent, text=label, style="Card.TLabel").grid(row=row, column=col, sticky="w", padx=(0, 10), pady=5)
    e = ttk.Entry(parent, textvariable=var, width=width)
    e.grid(row=row, column=col + 1, sticky="w", pady=5)
    if hint:
        ttk.Label(parent, text=hint, style="CardSub.TLabel").grid(row=row, column=col + 2, sticky="w", padx=10)
    return e


def autosave(widget, variables, save, delay=500):
    """입력값이 바뀌면 잠깐(0.5초) 뒤 저장. 저장 함수를 돌려준다(바로 저장이 필요할 때)."""
    job = [None]

    def later(*_):
        if job[0]:
            widget.after_cancel(job[0])
        job[0] = widget.after(delay, run)

    def run():
        job[0] = None
        save()
    for v in variables:
        v.trace_add("write", later)
    widget.bind("<Destroy>", lambda e: job[0] and e.widget is widget and run(), add="+")
    return later


class LoginFields:
    """카드 안 아이디·비밀번호 칸. 비밀번호는 이 PC의 윈도우 계정에서만 풀 수 있게 암호화해서 저장."""

    def __init__(self, g, row, app, key, hint):
        from cgv_gui import decrypt_pw
        self.app, self.key = app, key
        self.uid = tk.StringVar(value=app.settings.get(key + "_id", ""))
        self.pw = tk.StringVar(value=decrypt_pw(app.settings.get(key + "_pw_enc", "")))
        ttk.Label(g, text="아이디", style="Card.TLabel").grid(row=row, column=0, sticky="w", padx=(0, 10), pady=5)
        f = ttk.Frame(g, style="Panel.TFrame")
        f.grid(row=row, column=1, columnspan=2, sticky="w", pady=5)
        ttk.Entry(f, textvariable=self.uid, width=18).pack(side="left")
        ttk.Label(f, text="비밀번호", style="Card.TLabel").pack(side="left", padx=(14, 8))
        ttk.Entry(f, textvariable=self.pw, width=18, show="*").pack(side="left")
        ttk.Label(g, text=hint, style="CardSub.TLabel").grid(row=row + 1, column=1, columnspan=2, sticky="w")
        autosave(g, (self.uid, self.pw), self.save)

    def save(self):
        """저장하고 (아이디, 비밀번호)를 돌려준다. 아이디를 비우면 저장된 것도 지운다."""
        from cgv_gui import encrypt_pw
        uid, pw = self.uid.get().strip(), self.pw.get()
        try:
            enc = encrypt_pw(pw) if uid else ""
        except Exception:
            enc = ""
        self.app.settings[self.key + "_id"], self.app.settings[self.key + "_pw_enc"] = uid, enc
        self.app.save()
        return uid, pw


def parse_dates(text, today=None):
    """'12/19, 12/20' · '2026-12-19' · '20261219' → ['20261219', ...]. 잘못되면 ValueError."""
    import datetime
    import re
    today = today or datetime.date.today()
    out = []
    for part in re.split(r"[,\n;]+", text):
        part = part.strip()
        if not part:
            continue
        n = [int(x) for x in re.findall(r"\d+", part)]
        try:
            if len(n) == 1 and len(str(n[0])) == 8:
                d = datetime.date(n[0] // 10000, n[0] // 100 % 100, n[0] % 100)
            elif len(n) == 3:
                d = datetime.date(n[0] if n[0] > 99 else 2000 + n[0], n[1], n[2])
            elif len(n) == 2:
                d = datetime.date(today.year, n[0], n[1])
                if d < today:
                    d = datetime.date(today.year + 1, n[0], n[1])
            else:
                raise ValueError
        except ValueError:
            raise ValueError(f"날짜를 알 수 없어요: {part}  (예: 12/19 또는 2026-12-19)")
        if d < today:
            raise ValueError(f"지난 날짜예요: {part}")
        out.append(d.strftime("%Y%m%d"))
    return out


def date_adder(box, row, on_add, span=6):
    """날짜 칸 아래 '직접 추가' 한 줄. 아직 상영표에 없는 날짜도 넣을 수 있다."""
    from tkinter import messagebox
    f = ttk.Frame(box, style="Panel.TFrame")
    f.grid(row=row, column=0, columnspan=span, sticky="w", pady=(8, 0))
    var = tk.StringVar()
    ttk.Label(f, text="날짜 직접 추가", style="Card.TLabel").pack(side="left")
    e = ttk.Entry(f, textvariable=var, width=20)
    e.pack(side="left", padx=8)

    def add(_=None):
        try:
            days = parse_dates(var.get())
        except ValueError as ex:
            messagebox.showwarning("날짜", str(ex))
            return
        if days:
            on_add(days)
    e.bind("<Return>", add)
    ttk.Button(f, text="추가", command=add).pack(side="left")
    ttk.Label(f, text="예: 12/19, 12/20 (아직 안 열린 날도 돼요)", style="CardSub.TLabel").pack(side="left", padx=8)
    f.var, f.add = var, add
    return f


def after_row(g, row, f, on_toggle):
    """시간대 카드의 '이 시각 이후만' 한 줄. (켜기, 시각) 변수를 돌려준다."""
    on, t = tk.BooleanVar(value=bool(f.get("after_on"))), tk.StringVar(value=f.get("after_time") or "13:00")
    box = ttk.Frame(g, style="Panel.TFrame")
    box.grid(row=row, column=0, columnspan=6, sticky="w", pady=(8, 0))
    ttk.Checkbutton(box, text="이후만 예매", variable=on, style="Card.TCheckbutton", command=on_toggle).pack(side="left")
    ttk.Entry(box, textvariable=t, width=8).pack(side="left", padx=8)
    ttk.Label(box, text="이 시각이나 그 뒤에 시작하는 회차만 예매해요", style="CardSub.TLabel").pack(side="left")
    return on, t



def night_row(g, row, f):
    """시간대 카드의 '새벽 회차 빼기' 한 줄. (켜기, 시작, 끝) 변수를 돌려준다. 처음엔 켜짐·00:00~06:00."""
    on = tk.BooleanVar(value=bool(f.get("night_on", True)))
    a = tk.StringVar(value=f.get("night_from") or "00:00")
    b = tk.StringVar(value=f.get("night_to") or "06:00")
    box = ttk.Frame(g, style="Panel.TFrame")
    box.grid(row=row, column=0, columnspan=6, sticky="w", pady=(4, 0))
    ttk.Checkbutton(box, text="새벽 회차 빼기", variable=on, style="Card.TCheckbutton").pack(side="left")
    ttk.Entry(box, textvariable=a, width=8).pack(side="left", padx=(8, 0))
    ttk.Label(box, text=" ~ ", style="CardSub.TLabel").pack(side="left")
    ttk.Entry(box, textvariable=b, width=8).pack(side="left")
    ttk.Label(box, text="  이 사이에 시작하는 회차는 예매하지 않아요 (끝 시각은 예매 가능, 24:30 같은 표기 포함)",
              style="CardSub.TLabel").pack(side="left")
    return on, a, b


class HallBook:
    """관마다 알아낸 것: 추천 열·가운데 블럭·정중앙(rows, block, center)과 좌석 배치 글자(text). 설정에 저장돼 다음에도 쓴다.
    builtin: 미리 분석해 둔 값 {극장번호: {관: {...}}}"""

    def __init__(self, app, key, builtin):
        self.app, self.key, self.builtin = app, key, builtin

    def names(self, no):
        return set(self.builtin.get(no or "", {})) | set(self.app.settings.get(self.key, {}).get(no or "", {}))

    def find(self, no, hall):
        """적힌 글자에 맞는 관 이름. 꼭 같은 이름이 없으면, 그 글자가 들어간 관이 하나뿐일 때 그 관."""
        from cgv_gui import hall_match
        names, hall = self.names(no), hall.strip()
        if hall in names or not hall:
            return hall
        hit = [n for n in names if hall_match(hall, n)]
        return hit[0] if len(hit) == 1 else hall

    def info(self, no, hall):
        name = self.find(no, hall)
        return {**self.builtin.get(no or "", {}).get(name, {}),
                **self.app.settings.get(self.key, {}).get(no or "", {}).get(name, {})}

    def get(self, no, hall):
        """추천값 (없으면 None)."""
        h = self.info(no, hall)
        return h if h.get("rows") and h.get("block") and h.get("center") else None

    def text(self, no, hall):
        """저장해 둔 좌석 배치 글자 (없으면 '')."""
        h = self.info(no, hall)
        if not h.get("text"):
            return ""
        return h["text"] + (f"\n추천값: 열 {h['rows']} / 가운데 블럭 {h['block'][0]}-{h['block'][1]} / 정중앙 "
                            f"{','.join(map(str, h['center']))}" if h.get("rows") else "")

    def put(self, no, hall, learned, text):
        mine = self.app.settings.setdefault(self.key, {}).setdefault(no, {})
        new = dict(learned or {}, text=text)
        if mine.get(hall) != new:
            mine[hall] = new
            self.app.save()


class SeatPrefs:
    """영화관·관별로 내 좌석 설정을 저장하고 꺼낸다. 설정 파일의 seat_prefs[종류][극장번호][관이름]"""

    def __init__(self, app, kind):
        self.app, self.kind = app, kind

    def get(self, site, hall):
        return self.app.settings.get("seat_prefs", {}).get(self.kind, {}).get(site or "", {}).get(hall)

    def put(self, site, hall, value):
        root = self.app.settings.setdefault("seat_prefs", {})
        root.setdefault(self.kind, {}).setdefault(site, {})[hall] = value
        self.app.save()

    def remove(self, site, hall):
        self.app.settings.get("seat_prefs", {}).get(self.kind, {}).get(site or "", {}).pop(hall, None)
        self.app.save()


class JobList(ttk.Frame):
    """함께 감시할 목록. 지금 화면의 설정을 담아 두고, 감시할 때 모두 본다."""

    def __init__(self, master, app, key, get_form, put_form, name_of, detail):
        super().__init__(master, style="Panel.TFrame")
        self.detail = detail            # 항목 → (구역 목록, 확인할 것 목록)
        self.win = None
        self.app, self.key, self.get_form, self.put_form, self.name_of = app, key, get_form, put_form, name_of
        self.box = tk.Listbox(self, height=4, activestyle="none", exportselection=False, relief="flat",
                              highlightthickness=1, highlightbackground=BORDER, highlightcolor=ACCENT_MID,
                              background=WELL, foreground=TEXT, selectbackground=ACCENT_MID, selectforeground=TEXT,
                              font=font(9), bd=0)
        self.box.pack(fill="x")
        self.box.bind("<Double-Button-1>", self.on_double)
        self.box.bind("<Return>", lambda e: self.show())
        row = ttk.Frame(self, style="Panel.TFrame")
        row.pack(fill="x", pady=(6, 0))
        for text, cmd in (("지금 설정 추가", self.add), ("고른 것 바꾸기", self.replace), ("불러오기", self.load),
                          ("삭제", self.remove)):
            ttk.Button(row, text=text, command=cmd).pack(side="left", padx=(0, 6))
        ttk.Label(self, text="두 번 누르면 상세 정보를 볼 수 있어요.", style="CardSub.TLabel").pack(anchor="w", pady=(4, 0))
        self.draw()

    def on_double(self, e):
        i = self.box.nearest(e.y)
        box = self.box.bbox(i) if i >= 0 else None
        if box and box[1] <= e.y <= box[1] + box[3]:        # 빈 곳을 누른 것은 무시
            self.box.selection_clear(0, "end")
            self.box.selection_set(i)
            self.show()
        return "break"

    def show(self):
        """고른 항목의 상세 정보 창."""
        import job_detail
        i = self.sel()
        if i is None:
            return
        f = self.items()[i]
        if self.win is not None and self.win.winfo_exists():
            self.win.destroy()
        sections, warns = self.detail(f)

        def edit():
            if any(x is f for x in self.items()):       # 창을 연 뒤 순서가 바뀌었어도 그 항목을 고르고 불러온다
                k = next(n for n, x in enumerate(self.items()) if x is f)
                self.box.selection_clear(0, "end")
                self.box.selection_set(k)
                self.load()
        self.win = job_detail.show(self, self.name_of(f), sections, warns, edit)

    def items(self):
        return self.app.settings.setdefault(self.key, [])

    def draw(self):
        self.box.delete(0, "end")
        for f in self.items():
            self.box.insert("end", self.name_of(f))

    def sel(self):
        s = self.box.curselection()
        return s[0] if s else None

    def done(self, i=None):
        self.app.save()
        self.draw()
        if i is not None:
            self.box.selection_set(i)

    def add(self):
        f = self.get_form()
        if f:
            self.items().append(f)
            self.done(len(self.items()) - 1)

    def replace(self):
        i = self.sel()
        f = self.get_form() if i is not None else None
        if f:
            self.items()[i] = f
            self.done(i)

    def load(self):
        i = self.sel()
        if i is not None:
            self.put_form(self.items()[i])

    def remove(self):
        i = self.sel()
        if i is not None:
            del self.items()[i]
            self.done()


def page_header(parent, title, sub):
    h = ttk.Frame(parent, style="Bg.TFrame")
    h.pack(fill="x", pady=(0, 16))
    ttk.Label(h, text=title, style="Title.TLabel").pack(anchor="w")
    ttk.Label(h, text=sub, style="Sub.TLabel").pack(anchor="w", pady=(4, 0))
    return h


class StatusPill(tk.Canvas):
    """상태 표시 알약 (대기/실행 중/완료). 점 + 글자, 둥근 바탕."""
    COLORS = {"idle": ("#EBE1D5", SUB), "run": (ACCENT_SOFT, ACCENT), "ok": (OK_SOFT, OK),
              "warn": (WARN_SOFT, WARN), "err": (ERR_SOFT, ERR)}

    def __init__(self, master, text="대기", kind="idle"):
        self.back = bg_of(master)
        super().__init__(master, background=self.back, highlightthickness=0, bd=0, width=1, height=1)
        self.font = tkfont.Font(master=self, font=font(9, "semibold"))
        self.shown = None
        self.set(text, kind)

    def set(self, text, kind="idle"):
        if (text, kind) == self.shown:
            return
        self.shown = (text, kind)
        bg, fg = self.COLORS.get(kind, self.COLORS["idle"])
        pad, dot, gap = px(11), px(6), px(7)
        w = pad + dot + gap + self.font.measure(text) + pad + 1
        h = self.font.metrics("linespace") + px(9)
        self.configure(width=w, height=h)
        self.delete("all")
        round_rect(self, 0, 0, w, h, h // 2, bg, self.back, tag="pill")
        round_rect(self, pad, (h - dot) // 2, dot, dot, dot // 2, fg, bg, tag="dot")
        self.create_text(pad + dot + gap, h // 2, text=text, anchor="w", font=self.font, fill=fg)


def open_folder(p):
    Path(p).mkdir(parents=True, exist_ok=True)
    try:
        os.startfile(str(p))
    except Exception:
        pass


def quiet_popup(root, title, msg):
    """소리 없는 알림 창 (messagebox는 윈도우 알림음이 난다)."""
    w = tk.Toplevel(root)
    w.title(title)
    w.attributes("-topmost", True)
    ttk.Label(w, text=msg, padding=(24, 18), justify="left", wraplength=460).pack()
    ttk.Button(w, text="확인", command=w.destroy).pack(pady=(0, 14))
    w.bind("<Return>", lambda e: w.destroy())
    w.update_idletasks()
    w.geometry(f"+{root.winfo_rootx() + 80}+{root.winfo_rooty() + 80}")
    w.focus_force()
