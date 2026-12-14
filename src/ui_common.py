"""풍뎅이 공통 디자인: 색, 글꼴, 카드, 로그창, 입력칸 도우미."""
import json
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

# ---- 색 (밝은 테마, 인디고 포인트) ----
BG = "#F4F6FB"          # 내용 배경
CARD = "#FFFFFF"
BORDER = "#E4E7EE"
TEXT = "#111827"
SUB = "#6B7280"
ACCENT = "#5B5BD6"
SIDEBAR = "#0F172A"
SIDE_TXT = "#94A3B8"
SIDE_ACTIVE = "#1E293B"
OK = "#16A34A"
WARN = "#D97706"
ERR = "#DC2626"
LOG_BG = "#0B1220"
LOG_FG = "#D6DEEB"

FONT = "맑은 고딕"


def pick_font(root):
    global FONT
    fams = set(tkfont.families(root))
    for f in ("Pretendard", "Pretendard Variable", "Noto Sans KR", "맑은 고딕", "Malgun Gothic"):
        if f in fams:
            FONT = f
            break
    return FONT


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


def export_shared(d):
    """내 설정을 공유 파일로. 내용이 바뀐 때만 쓴다."""
    import time
    if not (APP_DIR / ".git").exists():
        return
    pub = public(d)
    if read_share(my_share())[1] == json.loads(json.dumps(pub)):
        return
    SHARE.mkdir(exist_ok=True)
    my_share().write_text(json.dumps({"saved_at": time.time(), "settings": pub}, ensure_ascii=False, indent=1),
                          encoding="utf-8", newline="\n")


def import_shared(d):
    """다른 컴퓨터가 더 나중에 바꾼 설정이 있으면 받는다. (받은 설정, 어느 컴퓨터) 또는 None"""
    import shutil
    mine = read_share(my_share())[0]
    best = max(((*read_share(p), p.stem) for p in SHARE.glob("*.json") if p != my_share()),
               key=lambda x: x[0], default=(0.0, None, ""))
    if best[1] is None or best[0] <= mine:
        return None
    if SETTINGS.exists():
        shutil.copy(SETTINGS, SETTINGS.with_name("예매도우미_설정_백업.json"))
    return merge_shared(d, best[1]), best[2], best[0]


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
            my_share().write_text(json.dumps({"saved_at": got[2], "settings": public(d)}, ensure_ascii=False, indent=1),
                                  encoding="utf-8", newline="\n")
    except Exception:
        pass            # 공유 설정에 문제가 있어도 이 PC 설정으로 켠다
    return d


def save_settings(d):
    try:
        SETTINGS.write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")
        export_shared(d)
    except OSError:
        pass


def setup_style(root):
    """sv_ttk(윈도우11 느낌) 위에 앱 색을 입힌다."""
    try:
        root.iconbitmap(default=str(APP_DIR / "icon.ico"))   # 모든 창의 아이콘
    except tk.TclError:
        pass
    try:
        import sv_ttk
        sv_ttk.set_theme("light", root)
        # sv_ttk는 테마가 바뀐 '뒤에' 전체 색(tk_setPalette)을 다시 칠한다.
        # 화면을 만들기 전에 그 처리를 끝내 두지 않으면 사이드바 같은 직접 칠한 색이 덮어써진다.
        root.update()
        root.unbind_class(root.winfo_class(), "<<ThemeChanged>>")
    except Exception:
        pass
    f = pick_font(root)
    st = ttk.Style(root)
    for name in ("TkDefaultFont", "TkTextFont", "TkMenuFont", "TkHeadingFont"):
        try:
            tkfont.nametofont(name, root).configure(family=f, size=10)
        except Exception:
            pass
    st.configure(".", font=(f, 10))
    st.configure("Panel.TFrame", background=CARD)
    st.configure("Bg.TFrame", background=BG)
    st.configure("Card.TLabel", background=CARD, foreground=TEXT)
    st.configure("CardSub.TLabel", background=CARD, foreground=SUB, font=(f, 9))
    st.configure("CardTitle.TLabel", background=CARD, foreground=TEXT, font=(f, 11, "bold"))
    st.configure("Title.TLabel", background=BG, foreground=TEXT, font=(f, 20, "bold"))
    st.configure("Sub.TLabel", background=BG, foreground=SUB, font=(f, 10))
    st.configure("Card.TCheckbutton", background=CARD)
    st.configure("Big.TLabel", background=CARD, foreground=TEXT, font=(f, 22, "bold"))
    st.configure("Accent.TButton", font=(f, 10, "bold"))
    return st


class Card(ttk.Frame):
    """흰 바탕 + 얇은 테두리 카드. title/sub 를 주면 머리글을 붙인다."""

    def __init__(self, master, title=None, sub=None, pad=16):
        outer = tk.Frame(master, background=BORDER)
        super().__init__(outer, style="Panel.TFrame", padding=pad)
        super().pack(fill="both", expand=True, padx=1, pady=1)
        self.outer = outer
        if title:
            ttk.Label(self, text=title, style="CardTitle.TLabel").pack(anchor="w")
        if sub:
            ttk.Label(self, text=sub, style="CardSub.TLabel", wraplength=900, justify="left").pack(anchor="w", pady=(2, 8))

    # 바깥 테두리 프레임을 배치한다
    def pack(self, **kw):
        self.outer.pack(**kw)
        return self

    def grid(self, **kw):
        self.outer.grid(**kw)
        return self


class LogBox(tk.Frame):
    """어두운 터미널 느낌 로그창."""

    def __init__(self, master, height=12):
        super().__init__(master, background=LOG_BG)
        self.text = tk.Text(self, height=height, background=LOG_BG, foreground=LOG_FG, insertbackground=LOG_FG,
                            relief="flat", bd=0, padx=12, pady=10, font=("Consolas", 10), wrap="word",
                            state="disabled")
        sb = ttk.Scrollbar(self, command=self.text.yview)
        self.text.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        self.text.pack(side="left", fill="both", expand=True)
        for tag, color in (("ok", "#4ADE80"), ("warn", "#FBBF24"), ("err", "#F87171"), ("dim", "#64748B"),
                           ("hi", "#A5B4FC")):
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


class ScrollArea(ttk.Frame):
    """세로 스크롤 영역. 안쪽은 .inner"""

    def __init__(self, master):
        super().__init__(master, style="Bg.TFrame")
        self.canvas = tk.Canvas(self, background=BG, highlightthickness=0, bd=0)
        sb = ttk.Scrollbar(self, command=self.canvas.yview)
        self.canvas.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        self.canvas.pack(side="left", fill="both", expand=True)
        self.inner = ttk.Frame(self.canvas, style="Bg.TFrame")
        win = self.canvas.create_window((0, 0), window=self.inner, anchor="nw")
        self.inner.bind("<Configure>", lambda e: self.canvas.configure(scrollregion=self.canvas.bbox("all")))
        self.canvas.bind("<Configure>", lambda e: self.canvas.itemconfigure(win, width=e.width))
        self.bind("<Enter>", lambda e: self.canvas.bind_all("<MouseWheel>", self.wheel))
        self.bind("<Leave>", lambda e: self.canvas.unbind_all("<MouseWheel>"))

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
                              highlightthickness=1, highlightbackground=BORDER, font=(FONT, 9))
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
    h.pack(fill="x", pady=(0, 14))
    ttk.Label(h, text=title, style="Title.TLabel").pack(anchor="w")
    ttk.Label(h, text=sub, style="Sub.TLabel").pack(anchor="w", pady=(2, 0))
    return h


class StatusPill(tk.Label):
    """오른쪽 위 상태 표시 (대기/실행 중/완료)."""
    COLORS = {"idle": ("#EEF0F5", SUB), "run": ("#E0E7FF", ACCENT), "ok": ("#DCFCE7", OK),
              "warn": ("#FEF3C7", WARN), "err": ("#FEE2E2", ERR)}

    def __init__(self, master, text="대기", kind="idle"):
        super().__init__(master, padx=12, pady=4, font=(FONT, 9, "bold"))
        self.set(text, kind)

    def set(self, text, kind="idle"):
        bg, fg = self.COLORS.get(kind, self.COLORS["idle"])
        self.configure(text="● " + text, background=bg, foreground=fg)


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
