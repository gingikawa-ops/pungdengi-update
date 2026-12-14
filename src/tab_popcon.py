"""팝콘D플레이 탭: 취소표 감시 (기간 전체 + 최우선 회차, [예매하기]까지 자동, 결제는 직접)."""
import ctypes
import datetime
import queue
import re
import tkinter as tk
from pathlib import Path
from tkinter import messagebox, ttk

import naver_pick as P
import popcon_core as core
import ui_common as U


def parse_times(text):
    """'14:30, 15:00, 아무거나' → ([(14, 30), (15, 0)], True). 누른 순서 그대로."""
    times, any_time = [], False
    for part in text.replace("，", ",").split(","):
        part = part.strip()
        if part in ("아무거나", "*", "아무"):
            any_time = True
            continue
        t = core.slot_time(part)
        if t and t not in times:
            times.append(t)
    return times, any_time


class PopconTab(ttk.Frame):
    def __init__(self, master, app):
        super().__init__(master, style="Bg.TFrame")
        self.app = app
        self.q = queue.Queue()
        self.worker = None
        s = app.settings

        U.page_header(self, "팝콘D플레이 취소표 감시",
                      "기간 안 모든 회차를 돌며 취소표를 찾고, 열리면 0원일 때 [결제하기]까지 눌러 줘요. 확인창과 다음 화면은 직접 하세요.")
        top = ttk.Frame(self, style="Bg.TFrame")
        top.pack(fill="both", expand=True)

        # 실행 카드를 먼저 오른쪽에 붙여서 창이 좁아도 [감시 시작] 버튼이 눌리지 않게 (네이버 탭과 같은 방식)
        r = U.Card(top, "실행").pack(side="right", fill="y")
        # 설정 카드
        area = U.ScrollArea(top)        # 창이 낮아도 아래 칸(아이디·비밀번호)까지 스크롤로 볼 수 있게
        area.pack(side="left", fill="both", expand=True, padx=(0, 12))
        c = U.Card(area.inner, "감시 설정").pack(fill="x")
        g = ttk.Frame(c, style="Panel.TFrame")
        g.pack(fill="x")
        # 기본값은 2차 사전예약(12/11~1/10, reserve/view/124) 기준 (2026-12-10). 예전 기본값(1차: 121, 12/1~12/10)을
        # 그대로 둔 설정은 한 번만 새 기본값으로 바꾼다 (배포판 받는 분이 처음 켜면 1차 주소·날짜가 떠 있었다).
        url, sd, ed, pd = (s.get("popcon_url", core.DEFAULT_URL), s.get("popcon_start", "12/11"),
                           s.get("popcon_end", "12/13"), s.get("popcon_prio_d", "12/11"))
        if not s.get("popcon_default_v2"):
            if url.strip().rstrip("/").endswith("/reserve/view/121"):
                url = core.DEFAULT_URL
            if (sd, ed, pd) == ("12/1", "12/10", "12/4"):
                sd, ed, pd = "12/11", "12/13", "12/11"
            app.settings["popcon_default_v2"] = True
        self.url = tk.StringVar(value=url)
        self.start_d = tk.StringVar(value=sd)
        self.end_d = tk.StringVar(value=ed)
        self.prio_d = tk.StringVar(value=pd)
        # 원하는 시간 (네이버처럼 눌러서 고르기, 누른 순서 = 우선순위). 예전 '최우선 시간'을 처음 값으로
        self.want_times = tk.StringVar(value=s.get("popcon_want_times", s.get("popcon_prio_t", "12:30")))
        # 확인 간격 기본값 1초 → 0.3초 (2026-12-09: 배포판 받는 분이 1초 그대로 두고 12/13 12:30을 놓침.
        # 가원 님 PC는 0.3초로 12/8 약 23만 번에 실패 3번). 예전 기본값 1을 그대로 둔 설정도 한 번만 0.3으로 바꾼다.
        iv = s.get("popcon_interval", "0.3")
        if not s.get("popcon_interval_v2"):
            if str(iv).strip() in ("1", "1.0"):
                iv = "0.3"
            app.settings["popcon_interval_v2"] = True
        # 배포판은 한 번만 0.05초로 (2026-12-09 가원 님 요청: 가원 님이 취소하는 표를 받는 분이 잡게)
        if core.IS_SHARE and not s.get("popcon_interval_v3"):
            iv = "0.05"
            app.settings["popcon_interval_v3"] = True
        self.interval = tk.StringVar(value=iv)
        self.day_until = tk.StringVar(value=s.get("popcon_day_until", ""))
        self.auto = tk.BooleanVar(value=s.get("popcon_auto", True))
        U.field(g, 0, "예약 페이지", self.url, width=52)
        U.field(g, 1, "감시 기간", self.start_d, width=8, hint="시작일 (월/일)")
        U.field(g, 2, "", self.end_d, width=8, hint="종료일")
        U.field(g, 3, "최우선 날짜", self.prio_d, width=8, hint="이 날짜부터 먼저 봐요")
        ttk.Label(g, text="원하는 시간", style="Card.TLabel").grid(row=4, column=0, sticky="nw", padx=(0, 10), pady=5)
        P.time_picker(g, self.want_times, start=(10, 0), end=(20, 30), select_all=True).grid(row=4, column=1, columnspan=2,
                                                                            sticky="w", pady=5)
        ttk.Label(g, text="고른 시간만 예매해요. 누른 순서대로 먼저 잡고, 다시 누르면 빠져요.\n[모두 선택]은 이미 고른 순서 뒤에 나머지 시간을 이른 순으로 붙여요.",
                  style="CardSub.TLabel", justify="left").grid(row=5, column=1, columnspan=2, sticky="w")
        # 날짜별 마지막 시간: 감시 기간의 날짜마다 고르는 칸 (2026-12-10 가원 님: 글로 적기는 불편 → 고르기로)
        ttk.Label(g, text="날짜별 마지막 시간", style="Card.TLabel").grid(row=6, column=0, sticky="nw", padx=(0, 10), pady=5)
        self.until_box = ttk.Frame(g, style="Panel.TFrame")
        self.until_box.grid(row=6, column=1, columnspan=2, sticky="w", pady=5)
        self.until_vars = {}
        self.build_until()
        for v in (self.start_d, self.end_d):
            v.trace_add("write", lambda *_: self.after(300, self.build_until))
        U.field(g, 7, "확인 간격(초)", self.interval, width=8, hint=f"최소 {core.MIN_INTERVAL:g}초 · 짧을수록 보안 확인이 뜰 수 있어요")
        ttk.Checkbutton(g, text="열리면 [예매하기] → 입장티켓 1장 → [결제하기]까지 자동 (0원일 때만)", variable=self.auto,
                        style="Card.TCheckbutton").grid(row=8, column=0, columnspan=3, sticky="w", pady=(8, 0))
        self.login = U.LoginFields(g, 9, app, "popcon", "팝콘D플레이(대원샵) 아이디. 네이버·카카오 로그인은 직접 해 주세요.")

        U.autosave(self, (self.url, self.start_d, self.end_d, self.prio_d, self.want_times, self.interval, self.auto,
                          self.day_until),
                   self.save)

        # 실행 카드 (위에서 먼저 붙여 둠)
        self.pill = U.StatusPill(r, "대기")
        self.pill.pack(anchor="w", pady=(0, 12))
        self.btn_start = ttk.Button(r, text="▶  로그인 · 감시 시작", command=self.start, style="Accent.TButton",
                                    width=24)
        self.btn_stop = ttk.Button(r, text="멈추기", command=self.stop, state="disabled", width=24)
        for b in (self.btn_start, self.btn_stop):
            b.pack(fill="x", pady=4)
        ttk.Separator(r).pack(fill="x", pady=10)
        self.log = U.StatusLine(r)
        self.log.pack(anchor="w")
        self.after(200, self.poll)

    # ----- 날짜별 마지막 시간 -----
    UNTIL_ALL = "끝까지"
    UNTIL_TIMES = [f"{h}:{m:02d}" for h in range(10, 21) for m in (0, 30)]

    def until_map(self):
        """저장된 글('12/12 17:00, ...') → {'12/12': '17:00'}"""
        out = {}
        for part in re.split(r"[,\n]+", self.day_until.get()):
            m = re.fullmatch(r"\s*(\d{1,2})\s*[/.\-]\s*(\d{1,2})\s*~?\s*(\d{1,2})\s*[:시]?\s*(\d{2})?.*", part)
            if m:
                out[f"{int(m[1])}/{int(m[2])}"] = f"{int(m[3])}:{int(m[4] or 0):02d}"
        return out

    def build_until(self):
        """감시 기간의 날짜마다 [요일 월/일 ▾시간] 칸을 만든다. 기본은 '끝까지'(그날 모든 시간)."""
        try:
            dates = self.period_dates()
        except Exception:
            dates = []
        keys = [f"{d.month}/{d.day}" for d in dates][:14]
        if keys == list(self.until_vars):
            return
        saved = self.until_map()
        for w in self.until_box.winfo_children():
            w.destroy()
        self.until_vars = {}
        if not keys:
            ttk.Label(self.until_box, text="감시 기간을 먼저 넣어 주세요", style="CardSub.TLabel").grid(row=0, column=0)
            return
        for i, (k, d) in enumerate(zip(keys, dates)):
            v = tk.StringVar(value=saved.get(k, self.UNTIL_ALL))
            self.until_vars[k] = v
            cell = ttk.Frame(self.until_box, style="Panel.TFrame")
            cell.grid(row=i // 4, column=i % 4, sticky="w", padx=(0, 14), pady=2)
            ttk.Label(cell, text=f"{k}({'월화수목금토일'[d.weekday()]})", style="Card.TLabel").pack(side="left", padx=(0, 4))
            cb = ttk.Combobox(cell, textvariable=v, values=[self.UNTIL_ALL] + self.UNTIL_TIMES, state="readonly", width=6)
            cb.pack(side="left")
            cb.bind("<<ComboboxSelected>>", lambda e: self.sync_until())
        ttk.Label(self.until_box, text="그날은 고른 시간 회차까지만 잡아요 (그 시간 포함). '끝까지'는 그날 모든 시간.",
                  style="CardSub.TLabel").grid(row=(len(keys) - 1) // 4 + 1, column=0, columnspan=4, sticky="w")
        self.sync_until()

    def sync_until(self):
        """고른 값을 글로 저장한다. 지금 기간 밖 날짜의 값은 그대로 둔다 (기간을 고쳐 쓰는 중에 지워지지 않게)."""
        keep = {k: t for k, t in self.until_map().items() if k not in self.until_vars}
        keep.update({k: v.get() for k, v in self.until_vars.items() if v.get() != self.UNTIL_ALL})
        self.day_until.set(", ".join(f"{k} {t}" for k, t in keep.items()))

    def period_dates(self):
        today = datetime.date.today()

        def parse(t):
            m, d = (int(x) for x in t.replace(".", "/").replace("-", "/").split("/")[:2])
            return datetime.date(today.year + (1 if m < today.month else 0), m, d)
        start, end = parse(self.start_d.get()), parse(self.end_d.get())
        if end < start or (end - start).days > 40:
            return []
        return [start + datetime.timedelta(days=i) for i in range((end - start).days + 1)]

    # ----- 폴더 (로그인 정보가 저장되는 곳) -----
    def dir(self):
        return Path(self.app.settings["popcon_dir"])

    def ensure_worker(self):
        if self.worker is None:
            base = self.dir()
            base.mkdir(parents=True, exist_ok=True)
            core.BASE, core.PROFILE, core.LOG_FILE = base, base / "browser_profile", base / "감시기록.txt"
            self.worker = core.Worker(self)
            self.worker.start()

    # ----- 설정 -----
    def save(self):
        self.app.settings.update(
            popcon_url=self.url.get().strip(), popcon_start=self.start_d.get(), popcon_end=self.end_d.get(),
            popcon_prio_d=self.prio_d.get(), popcon_want_times=self.want_times.get(),
            popcon_interval=self.interval.get(), popcon_auto=self.auto.get(), popcon_day_until=self.day_until.get())
        self.app.save()

    def cfg(self):
        today = datetime.date.today()

        def parse(t):
            m, d = (int(x) for x in t.replace(".", "/").replace("-", "/").split("/")[:2])
            return datetime.date(today.year + (1 if m < today.month else 0), m, d)

        start, end = parse(self.start_d.get()), parse(self.end_d.get())
        if end < start:
            raise ValueError
        dates = [start + datetime.timedelta(days=i) for i in range((end - start).days + 1)]
        times, any_time = parse_times(self.want_times.get())
        day_until = {}
        for part in re.split(r"[,\n]+", self.day_until.get()):
            if not part.strip():
                continue
            m = re.fullmatch(r"\s*(\d{1,2})\s*[/.\-]\s*(\d{1,2})\s*[~\s]\s*~?\s*(\d{1,2})\s*(?:[:시]\s*(\d{2})?\s*분?)?\s*(?:까지)?\s*", part)
            if not m:
                raise ValueError(f"날짜별 마지막 시간을 못 읽었어요: '{part.strip()}' (예: 12/12 17:00)")
            day_until[parse(f"{m[1]}/{m[2]}")] = (int(m[3]), int(m[4] or 0))
        if not times and not any_time:
            raise ValueError("원하는 시간을 하나 이상 골라 주세요.")
        self.save()
        uid, pw = self.login.save()
        return {"url": self.url.get().strip(), "id": uid, "pw": pw, "dates": dates, "prio_date": parse(self.prio_d.get()),
                "times": times, "any_time": any_time, "auto_reserve": self.auto.get(), "day_until": day_until,
                "interval": max(float(self.interval.get()), core.MIN_INTERVAL)}

    # ----- 버튼 -----
    def start(self):
        """브라우저 열기 → 로그인 → 감시까지 한 번에."""
        try:
            cfg = self.cfg()
        except ValueError as e:
            msg = str(e) if "시간" in str(e) else "날짜는 12/4처럼, 간격은 숫자로 입력하세요.\n(종료일은 시작일보다 뒤여야 해요)"
            messagebox.showerror("입력 오류", msg)
            return
        self.ensure_worker()
        self.btn_start.configure(state="disabled")
        self.btn_stop.configure(state="normal")
        self.pill.set("준비 중", "run")
        self.worker.cmds.put(("start", cfg))

    def stop(self):
        if self.worker:
            self.worker.monitoring.clear()

    def alert(self, msg):
        # 소리는 내지 않는다 (2026-12-01 요청: 전부 음소거, 텔레그램 알림은 그대로)
        self.app.show_tab("popcon")
        self.app.root.deiconify()
        self.app.root.lift()
        try:
            ctypes.windll.user32.FlashWindow(self.app.root.winfo_id(), True)
        except Exception:
            pass
        U.quiet_popup(self.app.root, "팝콘D플레이", msg)

    def poll(self):
        try:
            while not self.q.empty():
                kind, val = self.q.get()
                if kind == "log":
                    self.log.add(val)
                elif kind == "state":
                    self.pill.set(*val)
                elif kind == "stopped":
                    self.btn_start.configure(state="normal")
                    self.btn_stop.configure(state="disabled")
                    self.pill.set("멈춤", "idle")
                elif kind == "alert":
                    self.pill.set("확인 필요!", "ok" if "예매 가능" in val else "warn")
                    self.alert(val)
        except Exception as e:
            self.log.add(f"화면 오류: {e}")
        finally:
            self.after(200, self.poll)

    def shutdown(self):
        self.stop()
