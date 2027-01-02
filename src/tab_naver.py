"""네이버 예약 탭: 네이버 서버시간 새로고침 + [동의하고 예약하기] 직전까지 자동 진행 + 취소표 잡기."""
import datetime
import queue
import time
import tkinter as tk
from pathlib import Path
from tkinter import messagebox, ttk

import naver_core as core
import naver_pick as P
import ui_common as U


AVAIL_DEFAULT = "12/18~12/25"     # 2차 오픈 입장 기간
WANT_DEFAULT = (12, 18)           # 원하는 날짜가 다 빠지면 고를 날 (가원 님은 거의 무조건 12/18)


class NaverTab(ttk.Frame):
    def __init__(self, master, app):
        super().__init__(master, style="Bg.TFrame")
        self.app = app
        self.q = queue.Queue()
        self.worker = None
        self.pending = set()         # 예약창을 여는 중인 브라우저
        self.login_pending = False   # [1. 브라우저 3개 열기]로 연 창이 다 열리면 로그인 나눠 쓰기를 할지 (14차)
        self.sync_job = None
        self.offset = None
        s = app.settings

        U.page_header(self, "네이버 예약 오픈런",
                      "오픈 시각에 맞춰 새로고침해 예약까지 진행해요. 놓쳤으면 [취소표 잡기]로 빈자리가 날 때까지 살펴요.")

        # 서버시간 카드
        clock = U.Card(self, pad=14).pack(fill="x", pady=(0, 12))
        cl = ttk.Frame(clock, style="Panel.TFrame")
        cl.pack(fill="x")
        left = ttk.Frame(cl, style="Panel.TFrame")
        left.pack(side="left")
        ttk.Label(left, text="네이버 서버시간", style="CardSub.TLabel").pack(anchor="w")
        self.clock = tk.StringVar(value="--:--:--.-")
        ttk.Label(left, textvariable=self.clock, style="Big.TLabel").pack(anchor="w")
        self.offset_lbl = ttk.Label(left, text="서버시간을 맞추는 중…", style="CardSub.TLabel")
        self.offset_lbl.pack(anchor="w")
        self.pill = U.StatusPill(cl, "대기")
        self.pill.pack(side="right", anchor="n")
        # 12/14 가원 님: 예약 페이지가 닫히고 열리는 패턴을 서버시간 옆 빈칸에 짧게 (실행기록 분석, 네이버_예약페이지_패턴.md)
        pat = ttk.Frame(cl, style="Panel.TFrame")
        pat.pack(side="left", padx=(36, 12), anchor="n")
        # 12/14: 풍뎅이가 볼 때마다 기록에 더해 통계를 다시 낸다 (core.page_pattern) → 30초마다 새로 그림
        self.pat_title, self.pat_body = tk.StringVar(), tk.StringVar()
        ttk.Label(pat, textvariable=self.pat_title, style="CardSub.TLabel").pack(anchor="w")
        ttk.Label(pat, textvariable=self.pat_body, style="Card.TLabel", justify="left").pack(anchor="w")
        self.show_pattern()

        mid = ttk.Frame(self, style="Bg.TFrame")
        mid.pack(fill="both", expand=True)
        # 실행 칸을 먼저 오른쪽에 붙여서 창이 좁아도 잘리지 않게, 설정은 남는 자리에서 스크롤
        r = U.Card(mid, "실행").pack(side="right", fill="y", padx=(12, 0))
        area = U.ScrollArea(mid)
        area.pack(side="left", fill="both", expand=True)
        c = U.Card(area.inner, "예약 설정").pack(fill="x")
        g = ttk.Frame(c, style="Panel.TFrame")
        g.pack(fill="x")
        # 12/14 2차 오픈: 예전(1차 items/8255196) 주소·지난 오픈 날짜가 저장돼 있으면 2차 주소·12/14로 바로 바꾼다 (배포판을 받은 친구 PC가 손으로 안 고치게)
        url0 = s.get("naver_url") or core.DEFAULT_URL
        if "/items/8255196" in url0:
            url0 = core.DEFAULT_URL
        date0 = str(s.get("naver_date") or "2026-12-14")
        if date0 < "2026-12-14":
            date0 = "2026-12-14"
        self.url = tk.StringVar(value=url0)
        self.date = tk.StringVar(value=date0)
        # 12/14 가원 님: 새로고침 시각은 없애고 오픈 시각만 (창 1·2·3이 오픈 1·2·3초 전에 새로고침). 예전 설정은 마지막 시각 = 오픈 시각
        ot0 = str(s.get("naver_open_time") or "").strip() or \
            ([t.strip() for t in str(s.get("naver_times") or "15:00:00").split(",") if t.strip()] or ["15:00:00"])[-1]
        self.open_t = tk.StringVar(value=ot0)
        self.want_day = tk.StringVar(value=s.get("naver_want_day", "12/18"))
        # 예약 가능한 날 (12/11 가원 님): 원하는 날짜는 이 날들 중에서만 고른다. 2차 오픈(12/14 15:00) 입장 기간 12/18~12/25.
        self.avail = tk.StringVar(value=s.get("naver_avail", AVAIL_DEFAULT))
        self.want_times = tk.StringVar(value=s.get("naver_want_times", core.DEFAULT_TIMES))
        # 12/14: 취소표 간격 기본 0.5초 (예전 기본 5가 저장돼 있어도 0.5로)
        cs0 = str(s.get("naver_catch_sec") or "0.5").strip()
        # 12/15 가원 님: 한꺼번에 보내기는 체크박스로 껐다 켤 수 있게 (네이버가 막는 낌새가 보이면 바로 끄려고). 처음엔 켬
        self.salvo = tk.BooleanVar(value=s.get("naver_salvo", True) is not False)
        core.FIRE_SALVO = False     # 12/15 02:38: 네이버가 동시 요청을 'Duplicated'로 거절 → 항상 끔 (체크박스 없앰)
        self.catch_sec = tk.StringVar(value="0.5" if cs0 in ("5", "5.0") else cs0)
        # 12/16 가원 님: 시간 목록 직접 지켜보기(방법 B)는 체크박스로, 처음엔 꺼 둠 (실제 네이버에서 미확인)
        self.hwatch = tk.BooleanVar(value=s.get("naver_hwatch", False) is True)
        core.HOURLY_WATCH = bool(self.hwatch.get())
        U.field(g, 0, "예약 페이지", self.url, width=46)
        # 오픈 날짜: 달력에서 고르기 (12/14 가원 님)
        ttk.Label(g, text="오픈 날짜", style="Card.TLabel").grid(row=1, column=0, sticky="w", padx=(0, 10), pady=5)
        drow = ttk.Frame(g, style="Panel.TFrame")
        drow.grid(row=1, column=1, columnspan=2, sticky="w", pady=5)
        self.date_btn = ttk.Button(drow, textvariable=self.date, width=14, command=self.pick_open_date)
        self.date_btn.pack(side="left")
        ttk.Label(drow, text="📅 눌러서 달력에서 고르기", style="CardSub.TLabel").pack(side="left", padx=10)
        ttk.Label(g, text="오픈 시각", style="Card.TLabel").grid(row=2, column=0, sticky="w", padx=(0, 10), pady=5)
        trow = ttk.Frame(g, style="Panel.TFrame")
        trow.grid(row=2, column=1, columnspan=2, sticky="w", pady=5)
        ttk.Entry(trow, textvariable=self.open_t, width=10).pack(side="left")
        ttk.Label(trow, text="서버시간 · 창 1·2·3은 오픈 1·2·3초 전에 새로고침", style="CardSub.TLabel").pack(side="left", padx=10)
        # 원하는 날짜·시간 (2026-12-14 가원 님: '원하는 날짜'·'원하는 시간'·'날짜별 시간' 셋은 헷갈림 → 날짜별 시간 하나로).
        # 날짜를 누르면 그 날짜의 시간 칸이 열리고, 시간을 고른 날짜만 노린다. 날짜 순서 = 시간을 처음 고른 순서(①②…).
        # 예전 설정(naver_want_day·naver_want_times)은 이 안에서 계산해 그대로 쓴다 (오픈런·취소표 코드는 그대로).
        ttk.Label(g, text="원하는 날짜·시간", style="Card.TLabel").grid(row=4, column=0, sticky="nw", padx=(0, 10), pady=(8, 5))
        dbox = ttk.Frame(g, style="Panel.TFrame")
        dbox.grid(row=4, column=1, columnspan=2, sticky="w", pady=(8, 5))
        arow = ttk.Frame(dbox, style="Panel.TFrame")
        arow.pack(anchor="w", pady=(0, 4))
        ttk.Label(arow, text="예약 가능한 날", style="CardSub.TLabel").pack(side="left")
        ttk.Entry(arow, textvariable=self.avail, width=22).pack(side="left", padx=6)
        self.btn_avail = ttk.Button(arow, text="예약창에서 읽기", command=self.read_avail)
        self.btn_avail.pack(side="left")
        self.avail_hint = ttk.Label(dbox, text="", style="CardSub.TLabel", justify="left")
        self.avail_hint.pack(anchor="w")
        self.day_times = self.load_day_times(s)
        self.dt_rev = tk.IntVar(value=0)        # 날짜별 시간이 바뀔 때마다 올려서 자동 저장을 부른다
        self.dt_box = ttk.Frame(dbox, style="Panel.TFrame")
        self.dt_box.pack(anchor="w")
        self.dt_sel, self.dt_var, self.dt_pick, self.dt_keys = None, None, None, None
        self.avail_job, self.avail_shown, self.avail_ok = None, None, False
        self.build_days()
        self.avail.trace_add("write", lambda *_: self.avail_later())
        hbox = ttk.Frame(g, style="Panel.TFrame")
        hbox.grid(row=6, column=1, columnspan=2, sticky="w")
        ttk.Label(hbox, text="창마다 다른 시간을 나눠 노려요 → 날짜마다 시간은 3개 이상 고르세요.",
                  style="CardSub.TLabel", justify="left").pack(anchor="w")
        self.time_warn = ttk.Label(hbox, text="", style="CardSub.TLabel", foreground=U.WARN, justify="left")
        self.time_warn.pack(anchor="w")
        self.sync_want()
        # 12/14 가원 님: '자동 진행'·'마지막 버튼까지 자동' 체크는 당연한 거라 없애고 항상 켬
        U.autosave(self, (self.url, self.date, self.open_t, self.want_day, self.want_times,
                          self.catch_sec, self.avail, self.dt_rev), self.save)

        self.btn_login = ttk.Button(r, text="로그인용 창 열기", command=self.open_login, width=24)
        self.btn_open = ttk.Button(r, text="1. 브라우저 3개 열기", command=self.open_all, width=24)
        self.btn_start = ttk.Button(r, text="2. 예약 대기 시작", command=self.start, style="Accent.TButton",
                                    state="disabled", width=24)
        self.btn_catch_login = ttk.Button(r, text="취소표용 로그인 창 열기", command=self.open_catch_login, width=24)
        self.btn_catch = ttk.Button(r, text="취소표 잡기 시작 (창 1개)", command=self.start_catch, state="disabled",
                                    width=24)
        self.catch_ok = False        # 취소표용 브라우저에 로그인돼 있어야 [취소표 잡기 시작]이 켜진다
        self.btn_stop = ttk.Button(r, text="멈추기", command=self.stop, state="disabled", width=24)
        for b in (self.btn_login, self.btn_open, self.btn_start):
            b.pack(fill="x", pady=3)
        ttk.Separator(r).pack(fill="x", pady=(6, 4))
        row = ttk.Frame(r, style="Panel.TFrame")
        row.pack(fill="x", pady=(2, 2))
        ttk.Label(row, text="취소표 확인 간격", style="CardSub.TLabel").pack(side="left")
        ttk.Spinbox(row, textvariable=self.catch_sec, from_=core.CATCH_MIN_SEC, to=600, increment=0.5,
                    width=5).pack(side="left", padx=4)
        ttk.Label(row, text="초", style="CardSub.TLabel").pack(side="left")
        ttk.Checkbutton(r, text="빈 시간 직접 잡기 (날짜 하나만 고를 때 사용 권장)", variable=self.hwatch, style="Card.TCheckbutton",
                        command=self.set_hwatch).pack(anchor="w", pady=(0, 2))
        for b in (self.btn_catch_login, self.btn_catch, self.btn_stop):
            b.pack(fill="x", pady=3)
        self.catch_hint = ttk.Label(r, text="", style="CardSub.TLabel", wraplength=220, justify="left")
        self.catch_hint.pack(anchor="w")

        ttk.Separator(r).pack(fill="x", pady=8)
        self.log = U.StatusLine(r)
        self.log.pack(anchor="w")
        self.after(100, self.poll)
        self.after(500, self.check_catch_login)
        self.sync_later(0.3)

    def check_times(self):
        """날짜마다 원하는 시간이 창 수보다 적으면 알려 준다. 오픈런에선 창마다 다른 시간을 노려서(12/14 가원 님 결정: 지금처럼 나눠서),
        시간이 창 수보다 적으면 남는 창은 그 시간을 노리는 창이 실패할 때까지 새로고침만 하며 기다린다."""
        wins = len(core.Worker.installed()) or 3
        few = []
        for k in self.chosen_days():
            parts = [p.strip() for p in self.day_times[k].replace("，", ",").split(",") if p.strip()]
            if any(p in ("아무거나", "*", "아무") for p in parts):
                continue
            if len(parts) < wins:
                few.append(f"{k} {len(parts)}개")
        text = "" if not few else (
            f"⚠ 시간이 창 {wins}개보다 적은 날짜: {', '.join(few)} → 남는 창은 다른 창이 실패할 때까지 기다리기만 해요.")
        try:
            self.time_warn.configure(text=text)
        except Exception:
            pass

    # ---------- 예약 가능한 날 → 원하는 날짜 칩 ----------
    def avail_dates(self):
        """'예약 가능한 날' 칸의 날짜 목록. 틀렸으면 ValueError."""
        return P.parse_avail(self.avail.get())

    def avail_later(self):
        if self.avail_job:
            self.after_cancel(self.avail_job)
        self.avail_job = self.after(600, self.build_days)

    def build_days(self):
        """예약 가능한 날만 날짜 칩으로 보여 준다. 그 밖의 날짜는 노리지 않는다(시간은 지우지 않고 남겨 둠)."""
        self.avail_job = None
        try:
            dates = self.avail_dates()
        except ValueError:
            self.avail_hint.configure(text="예약 가능한 날은 12/18~12/25 또는 12/18, 12/20 처럼 적어 주세요. "
                                           "(고칠 때까지 전에 보이던 날짜 그대로)")
            self.avail_hint.pack(anchor="w", before=self.dt_box)
            if self.avail_shown is None:          # 처음부터 틀렸으면 기본 기간으로 보여 준다
                dates = P.parse_avail(AVAIL_DEFAULT)
            else:
                return
        else:
            self.avail_hint.configure(text="")     # 맞게 적었으면 설명 없이 (12/14 가원 님: 작은 글자 너무 너저분)
            self.avail_hint.pack_forget()
        if dates == self.avail_shown:
            return
        self.avail_shown = dates
        self.build_dtimes()
        self.sync_want()

    @classmethod
    def load_day_times(cls, s):
        """저장된 날짜별 시간 ('그 밖의 아무 시간이나'는 12/14 가원 님 요청으로 없앰 → [모두 선택]처럼 바꿔 둔다)."""
        return {k: cls.no_any(v) for k, v in cls._load_day_times(s).items()}

    @staticmethod
    def no_any(text):
        """'16:00, 아무거나' → '16:00, 10:30, 11:00, …' (고른 시간 뒤에 나머지 회차를 이른 순으로 = [모두 선택]과 같음)."""
        parts = [p.strip() for p in str(text).replace("，", ",").split(",") if p.strip()]
        if not any(p in ("아무거나", "*", "아무") for p in parts):
            return text
        keep = [p for p in parts if p not in ("아무거나", "*", "아무")]
        allt = [f"{h}:{m:02d}" for h in range(10, 22) for m in (0, 30) if (10, 30) <= (h, m) <= (21, 0)]
        norm = {f"{hm[0]}:{hm[1]:02d}" for hm in map(core.slot_hm, keep) if hm}
        return ", ".join(keep + [t for t in allt if t not in norm])

    @staticmethod
    def _load_day_times(s):
        """저장된 날짜별 시간. 이 화면을 처음 켤 때는 예전 '원하는 날짜'마다 예전 '원하는 시간'을 넣어 그대로 이어 간다
        (날짜 순서도 예전 원하는 날짜 순서). 날짜별 시간을 이미 따로 고른 날짜는 그대로 둔다."""
        saved = s.get("naver_day_times") if isinstance(s.get("naver_day_times"), dict) else {}
        saved = {k: str(v) for k, v in saved.items() if str(v).strip()}
        if s.get("naver_dt_v2"):
            return saved
        out = {}
        common = str(s.get("naver_want_times", core.DEFAULT_TIMES) or "")
        try:
            olds = [f"{m}/{d}" for m, d in core.parse_days(s.get("naver_want_day", "12/18")) if m]
        except ValueError:
            olds = []
        for k in olds:
            out[k] = saved.get(k) or common
        for k, v in saved.items():
            out.setdefault(k, v)
        s["naver_dt_v2"] = True
        return out

    def chosen_days(self):
        """시간을 고른 날짜 중 예약 가능한 날만, 고른 순서대로 ['12/18', '12/19']."""
        shown = {f"{d.month}/{d.day}" for d in (self.avail_shown or [])}
        return [k for k, v in self.day_times.items() if v.strip() and k in shown]

    def sync_want(self):
        """원하는 날짜 = 시간을 고른 날짜들(순서대로), 원하는 시간 = 1순위 날짜의 시간 (오픈런·취소표가 그대로 쓰는 값)."""
        days = self.chosen_days()
        self.want_day.set(", ".join(days))
        self.want_times.set(self.day_times[days[0]] if days else "")
        self.check_times()

    # ---------- 날짜별 원하는 시간 ----------
    def build_dtimes(self):
        """예약 가능한 날 칩을 그리고, 고른 날짜의 시간 칸을 연다. 따로 고른 날짜는 칩에 ✔."""
        dates = list(self.avail_shown or [])[:14]
        keys = [f"{d.month}/{d.day}" for d in dates]
        if keys != self.dt_keys:
            self.dt_keys = keys
            for w in self.dt_box.winfo_children():
                w.destroy()
            self.dt_pick = None
            if not keys:
                ttk.Label(self.dt_box, text="예약 가능한 날을 먼저 넣어 주세요", style="CardSub.TLabel").pack(anchor="w")
                return
            row = ttk.Frame(self.dt_box, style="Panel.TFrame")
            row.pack(anchor="w")
            self.dt_chips = {}
            for i, (k, d) in enumerate(zip(keys, dates)):
                c = P._chip(row, "", lambda k=k: self.pick_dtime(k), width=10)
                c.grid(row=i // 7, column=i % 7, padx=2, pady=2, sticky="w")
                self.dt_chips[k] = (c, f"{k}({P.WEEK[d.weekday()]})")
            # 12/14 저녁: 칸 수를 고정하면 화면 너비·글꼴에 따라 오른쪽 칸이 잘렸다(8개면 12/25, 7개면 12/24) →
            # 실제 보이는 너비에 들어가는 만큼만 한 줄에 놓는다 (창 크기가 바뀌면 다시 맞춤)
            self.dt_cols = None
            if not getattr(self, "_dt_flow_bound", False):
                self._dt_flow_bound = True
                self.dt_box.master.master.bind("<Configure>", lambda e: self.after_idle(self.flow_dtimes), add="+")
            self.after_idle(self.flow_dtimes)
            self.dt_hint = ttk.Label(self.dt_box, text="", style="CardSub.TLabel", justify="left")
            self.dt_hint.pack(anchor="w", pady=(2, 2))
            self.dt_area = ttk.Frame(self.dt_box, style="Panel.TFrame")
            self.dt_area.pack(anchor="w")
            self.dt_sel = None      # 칸을 새로 그렸으니 열려 있던 시간 칸도 닫힌 상태
        self.paint_dtimes()

    def flow_dtimes(self):
        """날짜 칸을 지금 보이는 너비에 맞춰 줄 바꿈한다 (한 줄 최대 7개, 최소 3개)."""
        try:
            chips = [c for c, _ in getattr(self, "dt_chips", {}).values()]
            if not chips or not chips[0].winfo_exists():
                return
            card = self.dt_box.master.master            # 날짜 칸이 든 카드 (이 너비 밖은 잘려 보임)
            card.update_idletasks()
            avail = card.winfo_width() - self.dt_box.master.winfo_x() - 12
            cw = max(c.winfo_reqwidth() for c in chips) + 4
            cols = max(3, min(7, avail // cw)) if avail > cw * 3 else (7 if card.winfo_width() <= 1 else 3)
            if cols == self.dt_cols:
                return
            self.dt_cols = cols
            for i, c in enumerate(chips):
                c.grid_configure(row=i // cols, column=i % cols)
        except Exception:
            pass

    def paint_dtimes(self):
        order = self.chosen_days()
        for k, (c, label) in getattr(self, "dt_chips", {}).items():
            n = order.index(k) if k in order else None
            sel = k == self.dt_sel
            mark = (P.CIRCLED[n] if n < len(P.CIRCLED) else str(n + 1)) + " " if n is not None else ""
            c.configure(text=mark + label,
                        background=P.ON_BG if sel else (U.ACCENT_MID if n is not None else P.OFF_BG),
                        foreground=P.ON_FG if sel else P.OFF_FG)
        if hasattr(self, "dt_hint"):
            self.dt_hint.configure(text=(
                "날짜를 눌러 시간을 고르세요 (고른 순서 = 우선순위 ①②…)"
                + (f"\n노리는 날짜: {' → '.join(order)}" if order else "\n⚠ 아직 시간을 고른 날짜가 없어요.")))

    def pick_dtime(self, k):
        """k 날짜의 시간 칸을 연다 (다시 누르면 닫음)."""
        if self.dt_pick is not None:
            self.dt_pick.destroy()
            self.dt_pick = None
        for w in self.dt_area.winfo_children():
            w.destroy()
        self.dt_sel = None if self.dt_sel == k else k
        if self.dt_sel:
            ttk.Label(self.dt_area, text=f"{self.dt_chips[k][1]}에 노릴 시간 (비우면 이 날짜는 안 노려요)",
                      style="Card.TLabel").pack(anchor="w", pady=(4, 2))
            self.dt_var = tk.StringVar(value=self.day_times.get(k, ""))
            self.dt_pick = P.time_picker(self.dt_area, self.dt_var, select_all=True, any_time=False)
            self.dt_pick.pack(anchor="w")
            first = next((x for x in self.chosen_days() if x != k), None)
            if first:
                ttk.Button(self.dt_area, text=f"{first} 시간 그대로 가져오기",
                           command=lambda: self.dt_var.set(self.day_times.get(first, ""))).pack(anchor="w", pady=(4, 0))
            self.dt_var.trace_add("write", lambda *_, k=k, v=self.dt_var: self.set_dtime(k, v))
        self.paint_dtimes()

    def set_dtime(self, k, var):
        if var.get().strip():
            self.day_times[k] = var.get()
        else:
            self.day_times.pop(k, None)
        if self.dt_pick is not None and var is self.dt_var:
            self.dt_pick.read()
        self.sync_want()
        self.paint_dtimes()
        self.dt_rev.set(self.dt_rev.get() + 1)

    def check_want_days(self):
        """원하는 날짜가 모두 예약 가능한 날 안에 있는지. 아니면 그 날짜들을 돌려준다."""
        try:
            ok = {(d.month, d.day) for d in self.avail_dates()}
        except ValueError:
            return []
        bad = []
        for m, d in core.parse_days(self.want_day.get()):
            if not any((m is None or m == mm) and int(d) == dd for mm, dd in ok):
                bad.append(f"{m}/{d}" if m else f"{d}일")
        return bad

    def days_ok(self, ask_empty=True):
        """시작 전: 원하는 날짜가 비었거나 예약 가능한 날 밖이면 알려 준다. 계속해도 되면 True."""
        bad = self.check_want_days()
        if bad:
            messagebox.showerror("원하는 날짜", f"{', '.join(bad)}은(는) 예약 가능한 날({self.avail.get()})이 아니에요.\n"
                                            "원하는 날짜를 다시 골라 주세요.")
            return False
        if not self.want_day.get().strip():
            messagebox.showerror("원하는 날짜·시간", "시간을 고른 날짜가 없어요.\n날짜를 누르고 그 날짜에 노릴 시간을 골라 주세요.")
            return False
        # 46차: 지난 오픈 때 쓰던 날짜(12/18)가 그대로 남아 있으면 1월엔 '올해 12월'로 알고 조용히 못 잡는다 → 시작 전에 막는다
        old = self.stale_days()
        if old and len(old) == len(core.parse_days(self.want_day.get())):       # (일부만 지난 날이면 남은 날로 그대로 한다)
            messagebox.showerror("원하는 날짜", f"원하는 날짜 {', '.join(old)}은(는) 지난 오픈 때 쓰던 날짜예요.\n\n"
                                            "[예약 가능한 날]을 이번 기간(예: 1/8~1/15)으로 바꾸고\n원하는 날짜와 시간을 다시 골라 주세요.")
            return False
        return True

    def stale_days(self, today=None):
        """원하는 날짜 중 이미 지난 날(지난 60일 안)인 것들. 네이버 예약은 몇 주 앞만 열려서 반년 뒤 같은 날짜일 수는 없다."""
        today, out = today or datetime.date.today(), []
        for m, d in core.parse_days(self.want_day.get()):
            for y in (today.year, today.year - 1):
                try:
                    if m and 0 < (today - datetime.date(y, int(m), int(d))).days <= 60:
                        out.append(f"{m}/{d}")
                        break
                except ValueError:
                    pass
        return out

    def open_time_ok(self, last):
        """오픈 날짜를 잘못 두면(지난 시험 날짜·다른 날) 오픈 순간을 통째로 놓친다 → 크게 어긋나면 한 번 묻는다 (17차).
        조금 늦게 누른 것(10분 안)은 묻지 않고 바로 시작한다 (지난 시각이면 오픈런을 바로 시작하는 기존 동작)."""
        now = datetime.datetime.now()
        if last < now - datetime.timedelta(minutes=10):
            today = datetime.datetime.combine(now.date(), last.time())
            if last.date() < now.date() and today > now:
                # 21차: 지난 날짜(예전에 쓰던 날짜 그대로)인데 오늘 같은 시각은 아직 안 옴 → 오늘로 바꾸자고 묻는다.
                # 예전엔 '그래도 지금 바로 오픈런을 시작할까요?'라서 [예]를 누르면 오픈 전에 오픈런이 다 끝나 버렸다.
                # 이제 [예] = 오늘로 바꿔서 시작(안전한 쪽), [아니요] = 시작 안 함.
                if messagebox.askyesno("오픈 날짜 확인", f"오픈 날짜가 {last:%m/%d}(이미 지난 날)로 되어 있어요.\n\n"
                                                       f"오늘({now:%m/%d}) {last:%H:%M:%S}로 바꿔서 시작할까요?\n"
                                                       "[아니요]를 누르면 시작하지 않아요 (오픈 날짜를 직접 고쳐 주세요)."):
                    self.date.set(now.date().isoformat())
                    self.log.add(f"오픈 날짜를 오늘({now:%Y-%m-%d})로 바꿨어요.")
                    return "today"
                return False
            return messagebox.askyesno("오픈 시각 확인", f"오픈 시각 {last:%m/%d %H:%M:%S}이(가) 이미 지났어요.\n"
                                                     "오픈 날짜를 오늘로 바꿔야 하는지 확인해 주세요.\n\n"
                                                     "그래도 지금 바로 오픈런을 시작할까요?")
        if last > now + datetime.timedelta(hours=12):
            return messagebox.askyesno("오픈 시각 확인", f"오픈 시각이 {last:%m/%d %H:%M:%S}예요 "
                                                     f"(지금부터 {(last - now).total_seconds() / 3600:.0f}시간 뒤).\n"
                                                     "날짜가 맞나요? 맞으면 [예]를 누르세요.")
        return True

    def show_pattern(self):
        """예약 페이지 열림·닫힘 패턴(기록·통계)을 서버시간 옆에 다시 그린다. 30초마다 (닫힘·열림을 보면 기록이 늘어남)."""
        try:
            title, body = core.page_pattern()
        except Exception as e:
            title, body = "📅 예약 페이지 패턴", f"(통계를 못 냈어요: {e.__class__.__name__})"
        self.pat_title.set(title)
        self.pat_body.set(body)
        self.after(30 * 1000, self.show_pattern)

    def pick_open_date(self):
        """오픈 날짜를 달력에서 고른다 (12/14 가원 님). 고르면 바로 닫힘."""
        if getattr(self, "cal_win", None) is not None and self.cal_win.winfo_exists():
            self.cal_win.lift()
            return
        try:
            cur = datetime.date.fromisoformat(self.date.get().strip())
        except ValueError:
            cur = datetime.date.today()
        top = tk.Toplevel(self)
        self.cal_win = top
        top.title("오픈 날짜")
        top.transient(self.winfo_toplevel())
        top.resizable(False, False)
        top.configure(background=U.CARD)
        b = self.date_btn
        top.geometry(f"+{b.winfo_rootx()}+{b.winfo_rooty() + b.winfo_height() + 4}")
        month = [cur.replace(day=1)]
        head = tk.Frame(top, background=U.CARD)
        head.pack(fill="x", padx=10, pady=(10, 4))
        title = tk.Label(head, background=U.CARD, foreground=U.TEXT, font=U.font(11, "semibold"))
        grid = tk.Frame(top, background=U.CARD)
        grid.pack(padx=10, pady=(0, 10))

        def shift(n):
            m = month[0].month - 1 + n
            month[0] = month[0].replace(year=month[0].year + m // 12, month=m % 12 + 1)
            draw()

        def choose(d):
            self.date.set(d.isoformat())
            top.destroy()

        def draw():
            for w in grid.winfo_children():
                w.destroy()
            m0 = month[0]
            title.configure(text=f"{m0.year}년 {m0.month}월")
            for i, wd in enumerate("일월화수목금토"):
                tk.Label(grid, text=wd, width=4, background=U.CARD,
                         foreground=U.ERR if i == 0 else (U.SAT if i == 6 else U.SUB)).grid(row=0, column=i, pady=(0, 2))
            d = m0 - datetime.timedelta(days=(m0.weekday() + 1) % 7)       # 그 주 일요일부터
            today = datetime.date.today()
            for r in range(1, 7):
                for c in range(7):
                    sel, inmon = d == cur, d.month == m0.month
                    lab = tk.Label(grid, text=str(d.day), width=4, pady=4, cursor="hand2",
                                   background=P.ON_BG if sel else (U.ACCENT_SOFT if d == today else U.CARD),
                                   foreground=P.ON_FG if sel else (U.TEXT if inmon else U.MUTED))
                    lab.grid(row=r, column=c, padx=1, pady=1)
                    lab.bind("<Button-1>", lambda e, d=d: choose(d))
                    d += datetime.timedelta(days=1)
        tk.Button(head, text="◀", relief="flat", background=U.CARD, foreground=U.SUB, activebackground=U.ACCENT_SOFT,
                  bd=0, cursor="hand2", command=lambda: shift(-1)).pack(side="left")
        title.pack(side="left", expand=True)
        tk.Button(head, text="▶", relief="flat", background=U.CARD, foreground=U.SUB, activebackground=U.ACCENT_SOFT,
                  bd=0, cursor="hand2", command=lambda: shift(1)).pack(side="right")
        draw()
        top.bind("<Escape>", lambda e: top.destroy())
        top.focus_set()

    def read_avail(self):
        """열린 예약창의 일정 데이터에서 예약 가능한 날을 읽어 칸을 채운다 (오픈 전이면 아직 안 나올 수 있음)."""
        if not self.worker or not self.worker.open_names():
            messagebox.showinfo("예약 가능한 날", "먼저 [1. 브라우저 3개 열기]로 예약창을 연 뒤 눌러 주세요.")
            return
        if self.worker.running.is_set():
            messagebox.showinfo("예약 가능한 날", "오픈런·취소표 잡기 중에는 읽지 않아요. 멈춘 뒤 눌러 주세요.")
            return
        self.btn_avail.configure(state="disabled")
        self.worker.submit(self.worker.read_avail())

    def dir(self):
        return Path(self.app.settings["naver_dir"])

    def ensure_worker(self):
        if self.worker is None:
            base = self.dir()
            base.mkdir(parents=True, exist_ok=True)
            core.BASE, core.PROFILES, core.LOG_FILE = base, base / "브라우저_프로필", base / "새로고침기록.txt"
            self.worker = core.Worker(self)
            self.worker.start()

    def set_hwatch(self):
        """빈 시간 직접 잡기(시간 목록 직접 지켜보기) 켬/끔. 살피는 중에도 바로 바뀐다."""
        core.HOURLY_WATCH = bool(self.hwatch.get())
        self.save()
        self.log.add("빈 시간 직접 잡기를 " + ("켰어요 → 원하는 날짜의 시간 목록을 직접 보고, 빈 시간이 보이면 바로 예약 요청을 보내요 (조회가 날짜 수만큼 늘어요)."
                                          if core.HOURLY_WATCH else "껐어요 → 평소 방식으로만 해요."))

    def set_salvo(self):
        """한꺼번에 보내기 켬/끔. 살피는 중에도 바로 바뀐다 (끄면 '몇 시인지 묻고 보내기'로)."""
        core.FIRE_SALVO = False     # 12/15 02:38: 네이버가 동시 요청을 'Duplicated'로 거절 → 항상 끔 (체크박스 없앰)
        self.save()
        self.log.add("한꺼번에 보내기를 " + ("켰어요 → 빈자리 신호가 오면 원하는 시간 전부에 동시에 보내요." if core.FIRE_SALVO
                                  else "껐어요 → 몇 시가 비었는지 물어본 뒤 그 시간에만 보내요."))

    def save(self):
        self.app.settings.update(naver_url=core.clean_url(self.url.get()), naver_catch_sec=self.catch_sec.get().strip(), naver_date=self.date.get(),
                                 naver_open_time=self.open_t.get().strip(), naver_auto=True, naver_salvo=bool(self.salvo.get()), naver_hwatch=bool(self.hwatch.get()),
                                 naver_want_day=self.want_day.get(), naver_want_times=self.want_times.get(),
                                 naver_avail=self.avail.get(), naver_day_times=dict(self.day_times), naver_dt_v2=True,
                                 naver_submit=True)
        self.app.save()

    def targets(self):
        day = datetime.date.fromisoformat(self.date.get().strip())
        open_dt = datetime.datetime.combine(day, datetime.time.fromisoformat(self.open_t.get().strip()))
        wins = len(self.worker.open_names()) if self.worker else 0
        return core.open_targets(open_dt, wins or 3)

    def auto_cfg(self):
        return core.parse_auto_cfg(True, self.want_day.get(), self.want_times.get(), True,
                                    day_times=self.day_times)

    # ----- 버튼 -----
    def open_login(self):
        """평범한 창에서 사람이 직접 로그인. 닫는 것도 사람이."""
        self.ensure_worker()
        names = self.worker.plain_open()
        if names:
            messagebox.showinfo("네이버 로그인", f"로그인용 창이 이미 열려 있어요: {', '.join(names)}")
            return
        if self.worker.open_names() or self.pending:
            messagebox.showinfo("네이버 로그인", "예약창을 먼저 모두 닫아 주세요.\n같은 로그인 정보를 쓰기 때문에 함께 열 수 없어요.")
            return
        self.save()
        self.worker.open_plain()
        if self.worker.plain:
            self.pill.set("로그인 후 창을 닫으세요", "warn")
        else:
            self.log.add("설치된 브라우저를 못 찾았어요.")

    def open_catch_login(self):
        """취소표 잡기에 쓸 그 브라우저 하나만 평범한 창으로 열어 직접 로그인."""
        self.ensure_worker()
        names = self.worker.plain_open()
        if names:
            messagebox.showinfo("네이버 로그인", f"로그인용 창이 이미 열려 있어요: {', '.join(names)}")
            return
        name = self.worker.catch_browser()
        if name is None:
            self.log.add("설치된 브라우저를 못 찾았어요.")
            return
        if name in self.worker.open_names() or name in self.pending:
            messagebox.showinfo("네이버 로그인", f"{name} 예약창이 이미 열려 있어요.\n"
                                            "그 창을 닫고 다시 누르거나, 그 창에서 바로 로그인하세요.")
            return
        self.save()
        self.worker.open_plain(only=[name])
        if self.worker.plain:
            self.pill.set(f"{name}에서 로그인 후 창을 닫으세요", "warn")

    def open_all(self):
        """예약창 3개 열기 (이미 열린 것은 그대로)."""
        self.ensure_worker()
        names = self.worker.plain_open()
        if names:
            messagebox.showinfo("네이버 예약", f"로그인용 창({', '.join(names)})을 먼저 닫아 주세요.\n"
                                            "같은 로그인 정보를 쓰기 때문에 함께 열 수 없어요.")
            return
        if self.pending:
            return              # 이미 여는 중
        self.save()
        self.pending = {n for n in self.worker.installed() if n not in self.worker.open_names()}
        if not self.pending:
            self.log.add("예약창이 이미 모두 열려 있어요." if self.worker.open_names() else "설치된 브라우저를 못 찾았어요.")
            return
        self.pill.set("브라우저 여는 중", "run")
        self.login_pending = True
        for name in self.pending:
            self.worker.submit(self.worker.open_named(name, core.clean_url(self.url.get())))

    def auto_sync(self):
        """서버시간을 알아서 맞춘다: 처음 한 번, 그 뒤 30분마다."""
        self.sync_job = None
        self.ensure_worker()
        self.worker.submit(self.worker.sync_only())
        self.sync_later(30 * 60)

    def sync_later(self, sec):
        if self.sync_job:
            self.after_cancel(self.sync_job)
        self.sync_job = self.after(int(sec * 1000), self.auto_sync)

    def start(self):
        try:
            targets = self.targets()
            cfg = self.auto_cfg()
            # 오픈런에서 못 잡으면 이어서 할 취소표 잡기 간격 (취소표 칸과 같은 값, 최소 CATCH_MIN_SEC)
            cfg["catch_sec"] = max(core.CATCH_MIN_SEC, float(self.catch_sec.get().strip() or 5))
            cfg["url"] = core.clean_url(self.url.get())
        except ValueError:
            messagebox.showerror("입력 오류", "오픈 날짜는 2026-11-30, 시각은 14:59:58,\n원하는 날짜는 12/4, 시간은 16:00 형식이에요.")
            return
        if not self.days_ok():
            return
        ok = self.open_time_ok(targets[-1])
        if not ok:
            return
        if ok == "today":       # 21차: 지난 오픈 날짜를 오늘로 고쳤다 → 예정 시각을 다시 만든다
            targets = self.targets()
        cfg["per_win"] = True       # 창 k는 오픈 k초 전에 한 번 새로고침 (core.open_targets)
        self.save()
        self.set_busy(True)
        self.pill.set("오픈 대기 중", "run")
        self.final_pill = False         # 끝났을 때 상태 표시를 '멈췄어요'로 바꿀지 (예약 완료 등이면 그대로 둠, 17차)
        self.log.add("예정: " + ", ".join(f"{t:%m/%d %H:%M:%S}" for t in targets)
                     + (f"  → 오픈런 ({self.want_day.get() or '날짜 그대로'}, {cfg['times'][0]} 우선)"
                        if cfg["auto"] else ""))
        self.worker.submit(self.worker.schedule(targets, cfg))

    def start_catch(self):
        try:
            cfg = core.parse_auto_cfg(True, self.want_day.get(), self.want_times.get(), True,
                                    day_times=self.day_times)
            sec = float(self.catch_sec.get().strip() or 5)
        except ValueError:
            messagebox.showerror("입력 오류", "원하는 날짜는 12/4 또는 12/4, 12/5,\n시간은 16:00, 새로고침 간격은 5 또는 1.5 처럼 적어 주세요.")
            return
        if not self.days_ok(ask_empty=False):
            return
        if sec < core.CATCH_MIN_SEC:
            messagebox.showinfo("취소표 잡기", f"새로고침 간격은 {core.CATCH_MIN_SEC:g}초보다 짧게 할 수 없어요.\n"
                                            f"{core.CATCH_MIN_SEC:g}초로 맞출게요.")
            self.catch_sec.set(f"{core.CATCH_MIN_SEC:g}")
            sec = core.CATCH_MIN_SEC
        if "*" in cfg["times"] and not cfg["days"]:
            if not messagebox.askyesno("취소표 잡기", "원하는 날짜가 비어 있고 시간도 '아무거나'예요.\n"
                                                    "화면에 보이는 아무 시간이나 잡아요. 이대로 시작할까요?"):
                return
        if self.hwatch.get():
            # 12/16 가원 님: 직접 잡기가 켜져 있으면 시작할 때 한 번 더 묻는다 (조회가 날짜 수만큼 늘어서 날짜 하나일 때 권장)
            n = len(cfg["days"] or [])
            if not messagebox.askyesno(
                    "빈 시간 직접 잡기", f"'빈 시간 직접 잡기'가 켜져 있어요. 고른 날짜는 {n}개예요.\n"
                                        + ("" if n <= 1 else "날짜가 여러 개면 조회가 그만큼 늘어요 (날짜 하나일 때 권장).\n")
                                        + "\n켠 채로 시작할까요?"):
                return
        cfg["url"] = core.clean_url(self.url.get())
        self.ensure_worker()
        names = self.worker.plain_open()
        if names:
            messagebox.showinfo("취소표 잡기", f"로그인용 창({', '.join(names)})을 먼저 닫아 주세요.")
            return
        if self.pending:
            messagebox.showinfo("취소표 잡기", "예약창을 여는 중이에요. 다 열린 뒤에 눌러 주세요.")
            return
        self.save()
        self.set_busy(True)
        self.pill.set("취소표 살피는 중", "run")
        self.final_pill = False
        self.worker.submit(self.worker.catch(cfg, sec))

    def check_catch_login(self):
        """3초마다: 취소표용 브라우저에 로그인돼 있는지 보고 [취소표 잡기 시작]을 켜고 끈다."""
        try:
            self.ensure_worker()
            name = self.worker.catch_browser()
            plain = self.worker.plain_open()
            if name is None:
                ok, hint = False, "설치된 브라우저를 못 찾았어요."
            elif name in plain:
                ok, hint = False, f"{name} 로그인 창에서 로그인한 뒤 그 창을 닫으면 켜져요."
            elif core.profile_logged_in(name):
                ok, hint = True, f"✅ {name} 로그인 확인 · 취소표 잡기를 시작할 수 있어요."
            else:
                ok, hint = False, f"🔑 [취소표용 로그인 창 열기]로 {name}에 먼저 로그인하세요."
            self.catch_ok = ok
            self.catch_hint.configure(text=hint)
            if not (self.worker and self.worker.running.is_set()):
                self.btn_catch.configure(state="normal" if ok else "disabled")
        except Exception:
            pass
        finally:
            self.after(3000, self.check_catch_login)

    def set_busy(self, busy):
        self.btn_start.configure(state="disabled" if busy else "normal")
        self.btn_catch.configure(state="disabled" if busy or not self.catch_ok else "normal")
        self.btn_stop.configure(state="normal" if busy else "disabled")

    def stop(self):
        if self.worker:
            self.worker.running.clear()

    def poll(self):
        try:
            while not self.q.empty():
                kind, val = self.q.get()
                if kind == "log":
                    self.log.add(val)
                elif kind == "opened":
                    self.pending.discard(val)
                    n = len(self.worker.open_names())
                    if n and not self.worker.running.is_set():
                        self.set_busy(False)
                    if not self.worker.running.is_set():
                        if self.pending:
                            self.pill.set(f"예약창 {n}개 · 여는 중 {len(self.pending)}개", "warn")
                        else:
                            self.pill.set(*((f"예약창 {n}개 준비 · 대기 시작을 누르세요", "ok") if n
                                            else ("브라우저를 못 열었어요", "err")))
                    if not self.pending and n and self.login_pending:
                        # [1. 브라우저 3개 열기]로 창이 다 열리면: 로그인된 창의 로그인을 나머지 창에 복사, 하나도 없으면
                        # 첫 창에 로그인 화면 (14차). 취소표 잡기가 여는 창은 따로 로그인을 확인하므로(ensure_login) 여기서 안 함.
                        self.login_pending = False
                        self.worker.submit(self.worker.login_setup(core.clean_url(self.url.get())))
                elif kind == "login_one":
                    self.pill.set(f"{val} 창에서 한 번만 로그인하세요", "warn")
                    self.log.add(f"🔑 {val} 창에 네이버 로그인 화면을 띄웠어요. 거기서 한 번만 로그인하면 나머지 창에도 "
                                 "자동으로 로그인돼요.")
                elif kind == "login_ok":
                    if not self.worker.running.is_set():
                        self.pill.set(f"예약창 {len(self.worker.open_names())}개 로그인 완료 · 대기 시작을 누르세요", "ok")
                elif kind == "avail":
                    self.btn_avail.configure(state="normal")
                    if val:
                        txt = P.fmt_avail(val)
                        self.log.add(f"📅 예약창에서 읽은 예약 가능한 날: {txt}")
                        got = {(d.month, d.day) for d in val}
                        lost = [f"{m}/{d}" for m, d in core.parse_days(self.want_day.get())
                                if not any((m is None or m == gm) and int(d) == gd for gm, gd in got)]
                        # 원하는 날짜가 빠지게 되면 (예: 오픈 전에 지난 기간을 읽음) 묻고 바꾼다
                        if not lost or messagebox.askyesno(
                                "예약 가능한 날", f"예약창에서 읽은 날: {txt}\n\n지금 원하는 날짜 {', '.join(lost)}이(가) "
                                                 "이 안에 없어서 빠져요. 이 날들로 바꿀까요?"):
                            self.avail.set(txt)
                    else:
                        self.log.add("📅 예약창에서 예약 가능한 날을 못 읽었어요 (아직 안 열렸거나 대기 화면). 칸은 그대로 둬요.")
                elif kind == "sync_fail":
                    self.offset_lbl.configure(text="서버시간을 못 맞췄어요. 1분 뒤 다시 해요.")
                    self.sync_later(60)
                elif kind == "offset":
                    self.offset = val
                    self.offset_lbl.configure(text=f"내 PC보다 {val:+.3f}초 · 이 시간 기준으로 새로고침해요")
                elif kind == "idle":
                    self.btn_stop.configure(state="disabled")
                    if self.worker and self.worker.open_names():
                        self.set_busy(False)
                    if not getattr(self, "final_pill", True):
                        # 17차: [멈추기] 뒤에도 '오픈 대기 중'으로 남아 아직 기다리는 줄 알 수 있었다
                        self.final_pill = True
                        self.pill.set("멈췄어요 · 다시 시작할 수 있어요", "idle")
                elif kind == "need_login":
                    self.pill.set(f"{val} 창에서 네이버 로그인하세요", "warn")
                    # 오픈런 준비(로그인 복사 실패)·오픈 전 확인·취소표 잡기 모두에서 쓰여서 '취소표 잡기'라고 못 박지 않는다 (14차)
                    self.log.add(f"🔑 {val} 창에서 네이버에 로그인하세요. 로그인하면 바로 이어서 진행해요.")
                elif kind == "catching":
                    self.pill.set("취소표 살피는 중", "run")
                elif kind == "caught":
                    self.log.add(f"🔔 취소표 발견! {val} → 진행 중")
                    self.pill.set("취소표 발견! 진행 중", "ok")
                    self.quiet_queue = time.time() + 10
                    self.app.show_tab("naver")
                elif kind == "picked":      # 오픈런에서 원하는 시간이 열려 고름 (17차: 예전엔 '취소표 발견'으로 떴음)
                    self.log.add(f"🔔 예약 열림! {val} → 진행 중")
                    self.pill.set("예약 열림! 진행 중", "ok")
                    self.quiet_queue = time.time() + 10
                    self.app.show_tab("naver")
                elif kind == "queue":
                    # 한 창이 입장·진행 중이면 다른 창의 대기 순번으로 상태 표시를 덮지 않는다 (17차: '입장!' 뒤 '대기열 4번째'로 되돌아감)
                    if val and time.time() >= getattr(self, "quiet_queue", 0.0):
                        nos = [n for n in val.values() if n]
                        self.pill.set(f"대기열 {min(nos):,}번째" if nos else "대기열에서 기다리는 중", "warn")
                elif kind == "enter":
                    self.log.add(f"🚪 {val} 창 입장! 안내된 시간 안에 예약을 끝내세요.")
                    self.pill.set(f"{val} 창 입장!", "ok")
                    self.quiet_queue = time.time() + 10
                elif kind == "ready":
                    self.final_pill = True
                    self.log.add(f"🔔 {val} — [동의하고 예약하기]를 누르세요!")
                    self.pill.set("예약 버튼만 누르세요!", "ok")
                elif kind == "booked":
                    self.final_pill = True
                    self.log.add(f"🎉 {val} — 예약 신청을 마쳤어요. 네이버 예약 내역에서 확인하세요.")
                    self.pill.set("예약 신청 완료!", "ok")
                elif kind == "done":
                    self.final_pill = True
                    self.pill.set("새로고침 끝", "ok")
                    self.app.show_tab("naver")
            if self.offset is not None:
                now = datetime.datetime.fromtimestamp(time.time() + self.offset)
                self.clock.set(f"{now:%H:%M:%S}.{now.microsecond // 100000}")
        except Exception as e:
            self.log.add(f"화면 오류: {e}")
        finally:
            self.after(100, self.poll)

    def shutdown(self):
        self.stop()
        try:        # 줄 서 있는 기록을 마저 쓰고 끈다 (15차: 기록 쓰기를 따로 하게 바뀜)
            core.LOGW.flush(1.0)
        except Exception:
            pass
