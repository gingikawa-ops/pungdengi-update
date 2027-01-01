"""CGV 탭: 설정을 이 화면에서 고르고, CGV 자동예매(cgv_watch.py)를 하위 프로세스로 돌린다.
설정(비밀번호 포함)은 파일이나 명령줄이 아니라 표준 입력으로 넘긴다."""
import datetime
import json
import os
import queue
import re
import subprocess
import sys
import threading
import time
import tkinter as tk
from itertools import takewhile
from pathlib import Path
from tkinter import messagebox, ttk

import job_detail as D
import ui_common as U

SRC_DIR = Path(__file__).resolve().parent
SPECIAL_HALL = re.compile(r"IMAX|4DX|SCREENX", re.I)     # 상영관 목록에 남길 특별관 (일반관은 안 보여 줌)
MARK = "@@CGV "      # 하위 프로세스가 목록을 돌려줄 때 줄 앞에 붙이는 표시


MUTEX = "CGV_AutoBooking_SingleInstance"
PID_FILE = "cgv_child.pid"   # 지금 돌고 있는 CGV 하위 프로세스 번호 (남은 것 정리용)


def kill_leftover():
    """전에 켠 풍뎅이가 남긴 CGV 하위 프로세스(와 그 크롬)를 끈다. 끈 게 있으면 True.
    풍뎅이는 한 번에 하나만 켜지므로, 지금 풍뎅이가 띄운 것이 아닌 CGV 하위 프로세스는 남은 것이다.
    번호가 다른 프로그램에 다시 쓰였을 수 있어서, 같은 실행 파일일 때만 끈다."""
    try:
        pid = int((Path.cwd() / PID_FILE).read_text(encoding="utf-8").strip())
    except Exception:
        return kill_leftover_by_cmdline()
    if pid == os.getpid():
        return kill_leftover_by_cmdline()
    try:
        import ctypes
        from ctypes import wintypes
        k32 = ctypes.windll.kernel32
        h = k32.OpenProcess(0x1000, False, pid)        # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return kill_leftover_by_cmdline()
        try:
            buf = ctypes.create_unicode_buffer(1024)
            n = wintypes.DWORD(1024)
            if not k32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(n)):
                return kill_leftover_by_cmdline()
        finally:
            k32.CloseHandle(h)
        if os.path.normcase(os.path.abspath(buf.value)) != os.path.normcase(os.path.abspath(sys.executable)):
            return kill_leftover_by_cmdline()
        subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=0x08000000)
        print("전에 켜 둔 CGV 자동예매가 남아 있어서 끄고 다시 시작해요.")
        return True
    except Exception:
        return False


def kill_leftover_by_cmdline():
    """번호 파일이 없을 때(예전 버전이 남긴 것): 명령줄에 --run-cgv 가 든 같은 실행 파일을 찾아 끈다."""
    try:
        exe = os.path.basename(sys.executable).replace("'", "")
        ps = ("Get-CimInstance Win32_Process -Filter \"Name='%s'\" | "
              "Where-Object { $_.CommandLine -like '*--run-cgv*' } | "
              "ForEach-Object { $_.ProcessId }" % exe)
        out = subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, text=True,
                             timeout=15, creationflags=0x08000000).stdout
        pids = [int(x) for x in out.split() if x.isdigit() and int(x) != os.getpid()]
        for pid in pids:
            subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=0x08000000)
        if pids:
            print("전에 켜 둔 CGV 자동예매가 남아 있어서 끄고 다시 시작해요.")
        return bool(pids)
    except Exception:
        return False


def child_cmd(workdir):
    if getattr(sys, "frozen", False):
        return [sys.executable, "--run-cgv", str(workdir)]
    return [sys.executable, str(SRC_DIR / "app_main.py"), "--run-cgv", str(workdir)]


def run_cgv_child(workdir):
    """하위 프로세스 쪽: CGV 폴더로 이동해 원래 cgv 프로그램의 __main__ 과 똑같이 실행."""
    os.chdir(workdir)
    # 텔레그램 보낼 때 처음 쓰는 모듈을 미리 불러 둔다 (임시 폴더가 지워져도 알림은 가게)
    try:
        import encodings.idna, stringprep, unicodedata, ssl, http.client, urllib.request, mimetypes  # noqa: F401
    except Exception:
        pass
    if sys.stdout is None:  # 창 없는 exe에서 파이프로 출력 보내기
        try:
            sys.stdout = open(1, "w", encoding="utf-8", errors="replace", buffering=1, closefd=False)
            sys.stderr = sys.stdout
        except Exception:
            sys.stdout = sys.stderr = open(os.devnull, "w")
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    try:
        with open(0, "rb", closefd=False) as f:
            job = json.loads(f.read().decode("utf-8"))
    except Exception as e:
        print(f"설정을 받지 못했어요: {e}")
        return
    import cgv_watch as cgv
    import ctypes
    k32 = ctypes.windll.kernel32
    k32.CreateMutexW(None, False, MUTEX)
    if k32.GetLastError() == 183 and kill_leftover():
        # 예전에 켜 둔 풍뎅이가 남긴 CGV를 끄고 다시 잡아 본다 (끝나는 데 잠깐 걸려요)
        for _ in range(20):
            time.sleep(0.25)
            k32.CreateMutexW(None, False, MUTEX)
            if k32.GetLastError() != 183:
                break
    if k32.GetLastError() == 183:
        if job["mode"] != "run":
            print(MARK + json.dumps({"error": "CGV 자동예매가 이미 실행 중이에요."}))
        else:
            cgv.popup("CGV 자동예매가 이미 실행 중이에요.\n먼저 켜 둔 프로그램의 크롬 창을 닫고 다시 실행하세요.")
        return
    try:
        (Path(workdir) / PID_FILE).write_text(str(os.getpid()), encoding="utf-8")
    except Exception:
        pass
    if job["mode"] != "run":
        try:
            res = cgv.query(job)
        except Exception as e:
            res = {"error": str(e)[:200]}
        print(MARK + json.dumps(res))       # ASCII 한 줄
        return
    cgv.start_log()
    try:
        cgv.main(job["settings"], job.get("jobs"))
    except KeyboardInterrupt:
        print("\n종료합니다.")
    except Exception as e:
        import traceback
        print(f"\n오류로 멈췄어요: {e}")
        traceback.print_exc()


class CgvTab(ttk.Frame):
    def __init__(self, master, app):
        super().__init__(master, style="Bg.TFrame")
        import cgv_gui
        import cgv_watch
        self.gui = cgv_gui
        self.app = app
        self.q = queue.Queue()
        self.proc = None
        self.mode = None                 # run / catalog / seatmap
        s = cgv_watch.current_settings()
        s.update(self.read_json("cgv_settings.json"))
        self.saved = s
        try:        # 미리 분석해 둔 관별 좌석
            self.halls = json.loads((SRC_DIR / "cgv_seats.json").read_text(encoding="utf-8"))
        except Exception:
            self.halls = {}
        self.book = U.HallBook(app, "cgv_halls", self.halls)
        self.cat = self.read_json("cgv_catalog.json")      # 마지막으로 불러온 극장·날짜·영화
        if not self.cat.get("regions") or not self.cat.get("sites"):
            # 아직 [불러오기]를 안 한 PC: 함께 넣어 둔 지역·극장 목록(2026-11-30)으로 고를 수 있게
            try:
                self.cat.update(json.loads((SRC_DIR / "cgv_theaters.json").read_text(encoding="utf-8")))
            except Exception:
                pass
        fm = self.app.settings.get("cgv_form") or {}           # 마지막으로 화면에 적어 둔 값 (자동 저장)
        if fm.get("theater_name"):
            s.update(theater_name=fm["theater_name"], site_no=fm.get("site_no") or s.get("site_no"))
        s.update({k: fm[k] for k in ("movie_keyword", "screen_keyword", "seats_n", "row_priority", "center_first",
                                     "date_before_seat", "beep_on", "max_bookings", "poll_sec", "voucher") if k in fm})
        today = datetime.date.today().strftime("%Y%m%d")
        self.picked = {d for d in fm.get("dates", s.get("dates", [])) if d >= today}
        self.date_vars = {}

        U.page_header(self, "CGV 자동 예매",
                      "아래 설정을 고르고 [감시 시작]을 누르면 자리를 잡고, 토스 결제 QR을 텔레그램으로 보내요. "
                      "IMAX 관람권 결제를 켜면 결제까지 해요.")
        body = ttk.Frame(self, style="Bg.TFrame")
        body.pack(fill="both", expand=True)
        r = U.Card(body, "실행").pack(side="right", fill="y", padx=(12, 0))
        self.build_run(r)
        area = U.ScrollArea(body)
        area.pack(side="left", fill="both", expand=True)
        self.build_form(area.inner, s)
        if "tiers" in fm:
            self.put_time(fm["tiers"])
        for var, key in ((self.block, "center_block"), (self.center, "center_seats")):
            if key in fm:
                var.set(fm[key])
        if "login_id" in fm:
            self.uid.set(fm["login_id"])
            self.pw.set(self.gui.decrypt_pw(fm.get("login_pw_enc", "")))
            self.save_login.set(fm.get("save_login", False))
        self.fill_lists()
        self.show_saved_map()
        self.later = U.autosave(self, [self.region, self.site, self.movie, self.screen, self.seats_n, self.rows,
                                       self.after_on, self.after_time, self.night_on, self.night_from, self.night_to,
                                       self.block, self.center, self.center_first, self.date_first, self.prime_only, self.uid, self.pw,
                                       self.save_login, self.beep, self.maxb, self.poll_sec, self.voucher,
                                       self.late_on, self.late_min]
                                + [self.time_from, self.time_to], self.save_form)
        self.after(150, self.poll)

    # ----- 파일 -----
    def dir(self):
        return Path(self.app.settings["cgv_dir"])

    def read_json(self, name):
        try:
            return json.loads((self.dir() / name).read_text(encoding="utf-8"))
        except Exception:
            return {}

    # ----- 화면 -----
    def build_run(self, r):
        self.pill = U.StatusPill(r, "대기")
        self.pill.pack(anchor="w", pady=(0, 12))
        self.btn_load = ttk.Button(r, text="불러오기 (극장·날짜·영화)", command=self.load, width=24)
        self.btn_run = ttk.Button(r, text="▶  감시 시작", command=self.run, style="Accent.TButton", width=24)
        self.btn_stop = ttk.Button(r, text="멈추기 (크롬도 닫힘)", command=self.stop, state="disabled", width=24)
        for b in (self.btn_load, self.btn_run, self.btn_stop):
            b.pack(fill="x", pady=4)
        ttk.Separator(r).pack(fill="x", pady=10)
        self.status = U.StatusLine(r)
        self.status.pack(anchor="w")
        self.log = self.status
        ttk.Label(r, text="[불러오기]를 누르면 CGV 크롬이 잠깐 열렸다 닫혀요.\n\n로그인이 필요하면 아이디·비밀번호는 자동으로 "
                          "채워요. 보안문자는 크롬 창에서 직접 입력하세요.",
                  style="CardSub.TLabel", wraplength=230, justify="left").pack(side="bottom", anchor="w")

    def build_form(self, p, s):
        def card(title, sub=None):
            c = U.Card(p, title, sub, pad=12).pack(fill="x", pady=(0, 10))
            g = ttk.Frame(c, style="Panel.TFrame")
            g.pack(fill="x", pady=(6, 0))
            return g

        def lab(g, text, row, col=0, sub=False):
            ttk.Label(g, text=text, style="CardSub.TLabel" if sub else "Card.TLabel").grid(
                row=row, column=col, sticky="w", padx=(0, 8), pady=3)

        def check(g, text, var, row, span=4):
            ttk.Checkbutton(g, text=text, variable=var, style="Card.TCheckbutton").grid(
                row=row, column=0, columnspan=span, sticky="w", pady=2)

        g = card("극장", "CGV '자주가는 CGV'에 등록돼 있어야 해요.")
        self.region, self.site = tk.StringVar(), tk.StringVar()
        self.cb_region = ttk.Combobox(g, textvariable=self.region, state="readonly", width=14)
        self.cb_site = ttk.Combobox(g, textvariable=self.site, state="readonly", width=26)
        self.cb_region.grid(row=0, column=0, padx=(0, 8))
        self.cb_site.grid(row=0, column=1)
        self.cb_region.bind("<<ComboboxSelected>>", lambda e: self.on_region())
        self.cb_site.bind("<<ComboboxSelected>>", lambda e: (self.on_site(), self.fill_seats()))

        self.date_box = card("날짜", "여러 개 고를 수 있어요. ★ = 고른 영화의 상영이 있는 날")

        g = card("영화 · 상영관")
        self.movie = tk.StringVar(value=s.get("movie_keyword", ""))
        self.screen = tk.StringVar(value=s.get("screen_keyword", ""))
        lab(g, "영화 제목", 0)
        self.cb_movie = ttk.Combobox(g, textvariable=self.movie, width=34)
        self.cb_movie.grid(row=0, column=1, sticky="w")
        lab(g, "일부만 써도 돼요. 개봉 전이면 직접 입력", 0, 2, True)
        lab(g, "상영관", 1)
        self.cb_screen = ttk.Combobox(g, textvariable=self.screen, width=34)
        self.cb_screen.grid(row=1, column=1, sticky="w")
        lab(g, "IMAX·4DX·SCREENX 관만 보여요. 고르면 좌석 추천값을 채워요", 1, 2, True)
        self.cb_screen.bind("<<ComboboxSelected>>", lambda e: self.fill_seats())
        for ev in ("<<ComboboxSelected>>", "<FocusOut>"):
            self.cb_movie.bind(ev, lambda e: self.draw_dates())

        g = card("시간대", "회차 시작 시각. 끝을 비우면 마지막 회차까지, 이 밖의 시간은 예매하지 않아요.")
        show = lambda t: f"{t[:2]}:{t[2:]}" if t else ""
        lo, hi = self.gui.one_time([(show(a), show(b) if b < "2900" else "") for a, b in s.get("time_tiers", [])])
        self.time_from, self.time_to = tk.StringVar(value=lo), tk.StringVar(value=hi)
        box = ttk.Frame(g, style="Panel.TFrame")
        box.grid(row=0, column=0, columnspan=6, sticky="w")
        ttk.Label(box, text="시간 지정", style="Card.TLabel").pack(side="left")
        ttk.Entry(box, textvariable=self.time_from, width=8).pack(side="left", padx=(8, 0))
        ttk.Label(box, text=" ~ ", style="Card.TLabel").pack(side="left")
        ttk.Entry(box, textvariable=self.time_to, width=8).pack(side="left")
        self.after_on, self.after_time = U.after_row(g, 3, self.app.settings.get("cgv_form") or {}, self.after_note)
        self.night_on, self.night_from, self.night_to = U.night_row(g, 4, self.app.settings.get("cgv_form") or {})

        g = card("좌석")
        cb = s.get("center_block")
        self.seats_n = tk.StringVar(value=str(s.get("seats_n", 2)))
        self.rows = tk.StringVar(value=s.get("row_priority", "HGFIJE"))
        self.block = tk.StringVar(value=f"{cb[0]}-{cb[1]}" if cb else "")
        self.center = tk.StringVar(value=",".join(str(x) for x in s.get("center_seats", [])))
        self.center_first = tk.BooleanVar(value=s.get("center_first", True))
        self.prime_only = tk.BooleanVar(value=(self.app.settings.get("cgv_form") or {}).get("prime_only", False))
        self.date_first = tk.BooleanVar(value=s.get("date_before_seat", False))
        lab(g, "연석 수", 0)
        ttk.Spinbox(g, from_=1, to=4, textvariable=self.seats_n, width=6).grid(row=0, column=1, sticky="w")
        for i, (t, v, h) in enumerate([("열 우선순위", self.rows, "앞이 1순위. 예: HGFIJE"),
                                       ("허용 좌석 번호", self.block, "예: 16-29, 비우면 가운데 블럭 자동"),
                                       ("정중앙 좌석", self.center, "예: 22,23 (가까울수록 우선)")], 1):
            lab(g, t, i)
            ttk.Entry(g, textvariable=v, width=18).grid(row=i, column=1, sticky="w")
            lab(g, "  " + h, i, 2, True)
        check(g, "정중앙 자리를 열 순서보다 먼저 (끄면 열 순서가 먼저)", self.center_first, 4)
        check(g, "좌석보다 앞 날짜를 먼저", self.date_first, 5)
        ttk.Checkbutton(g, text="프라임존만 예매 (용산 4DX관. 켜면 열과 번호도 프라임존으로 바뀌어요)", variable=self.prime_only,
                        style="Card.TCheckbutton", command=self.on_prime).grid(row=6, column=0, columnspan=4, sticky="w", pady=2)
        self.before_prime = None        # 체크하기 전 열·번호·정중앙 (체크를 풀면 되돌린다)
        self.prefs = U.SeatPrefs(self.app, "cgv")
        ttk.Button(g, text="이 관의 내 좌석으로 저장", command=self.save_hall).grid(
            row=7, column=2, columnspan=2, sticky="w", padx=(8, 0), pady=(6, 0))
        self.btn_map = ttk.Button(g, text="상영관 좌석 배치 보기", command=self.show_map)
        self.btn_map.grid(row=7, column=0, columnspan=2, sticky="w", pady=(6, 0))
        self.map_lbl = ttk.Label(g, style="CardSub.TLabel", font=("Consolas", 9), justify="left")
        self.map_lbl.grid(row=8, column=0, columnspan=4, sticky="w")

        g = card("함께 감시할 목록", "비워 두면 위 설정 하나만, 담아 두면 담은 것을 모두 감시해요. 위쪽이 먼저예요.")
        self.jobs = U.JobList(g, self.app, "cgv_jobs", self.job_form, self.put_form, self.job_name,
                              self.job_detail)
        self.jobs.grid(row=0, column=0, sticky="we")
        g.columnconfigure(0, weight=1)

        g = card("CGV 로그인", "CJ ONE 아이디. 비밀번호는 이 PC의 윈도우 계정에서만 풀 수 있게 암호화해서 저장해요.")
        self.uid = tk.StringVar(value=s.get("login_id", ""))
        self.pw = tk.StringVar(value=self.gui.decrypt_pw(s.get("login_pw_enc", "")))
        self.save_login = tk.BooleanVar(value=bool(s.get("login_id")))
        lab(g, "아이디", 0)
        ttk.Entry(g, textvariable=self.uid, width=18).grid(row=0, column=1, sticky="w")
        lab(g, "  비밀번호", 0, 2)
        ttk.Entry(g, textvariable=self.pw, width=18, show="*").grid(row=0, column=3, sticky="w")
        check(g, "이 PC에 저장", self.save_login, 1)

        g = card("기타")
        self.beep = tk.BooleanVar(value=s.get("beep_on", False))
        self.maxb = tk.StringVar(value=str(s.get("max_bookings", 1)))
        self.poll_sec = tk.StringVar(value=str(s.get("poll_sec", 1.0)))
        lab(g, "감시 간격(초)", 0)
        ttk.Spinbox(g, from_=0.5, to=60, increment=0.5, textvariable=self.poll_sec, width=6).grid(row=0, column=1, sticky="w")
        lab(g, "  너무 짧으면 CGV가 막을 수 있어요 (권장 1~3초)", 0, 2, True)
        lab(g, "결제 몇 건이면 끝낼지", 1)
        ttk.Spinbox(g, from_=0, to=10, textvariable=self.maxb, width=6).grid(row=1, column=1, sticky="w")
        lab(g, "  0 = 계속", 1, 2, True)
        # 2026-12-18 깅이: 메가박스처럼 사 둔 IMAX 관람권으로 결제까지 (감시 목록의 모든 항목에 같이 적용)
        self.voucher = tk.BooleanVar(value=bool(s.get("voucher", False)))
        check(g, "IMAX 영화관람권으로 결제까지 자동 (0원일 때만, 안 되면 토스 QR)", self.voucher, 2)
        # 2026-12-27 깅이: 상영 몇 분 전까지 잡을지. 관람권처럼 화면 값을 감시 목록의 모든 항목에 같이 쓴다 ([고른 것 바꾸기] 필요 없음)
        fm = self.app.settings.get("cgv_form") or {}
        self.late_on = tk.BooleanVar(value=bool(fm.get("late_on", False)))
        self.late_min = tk.StringVar(value=str(fm.get("late_min") or "10"))
        ttk.Checkbutton(g, text="상영 몇 분 전까지 잡기", variable=self.late_on, style="Card.TCheckbutton").grid(
            row=3, column=0, sticky="w", pady=2)
        ttk.Spinbox(g, from_=0, to=180, increment=5, textvariable=self.late_min, width=6).grid(row=3, column=1, sticky="w")
        lab(g, "  끄면 30분 전까지. 20분 전부터 잡은 표는 CGV에서 취소가 안 돼요", 3, 2, True)
        # 소리 알림은 전부 꺼서 체크박스도 숨김 (2026-12-01)

    # ----- 목록 -----
    def site_no(self):
        code = next((c for c, n in self.cat.get("regions", []) if n == self.region.get()), None)
        no = next((no for g, no, n in self.cat.get("sites", []) if n == self.site.get() and code in (None, g)), None)
        if no is None and self.site.get() == self.saved.get("theater_name"):
            no = self.saved.get("site_no")      # 목록을 아직 안 불러왔을 때: 저장된 극장
        return no

    def fill_lists(self):
        regions, sites = self.cat.get("regions", []), self.cat.get("sites", [])
        self.cb_region["values"] = [n for _, n in regions]
        if not self.site.get():
            cur = next((x for x in sites if x[1] == self.saved.get("site_no")), None)
            self.site.set(cur[2] if cur else self.saved.get("theater_name", ""))
            if cur:
                self.region.set(next((n for c, n in regions if c == cur[0]), ""))
        elif not self.region.get():
            cur = next((x for x in sites if x[2] == self.site.get()), None)
            if cur:
                self.region.set(next((n for c, n in regions if c == cur[0]), ""))
        self.site_values()
        self.on_site()

    def site_values(self):
        code = next((c for c, n in self.cat.get("regions", []) if n == self.region.get()), None)
        names = [n for g, no, n in self.cat.get("sites", []) if g == code]
        self.cb_site["values"] = names
        return names

    def on_region(self):
        names = self.site_values()
        if names and self.site.get() not in names:
            self.site.set(names[0])
        self.on_site()
        self.fill_seats()

    def loaded(self):
        """지금 고른 극장으로 불러온 날짜·영화 (없으면 빈 것)."""
        no = self.site_no()
        return self.cat.get("by_site", {}).get(no, {"dates": [], "shows": {}}) if no else {"dates": [], "shows": {}}

    def on_site(self):
        shows = [x for v in self.loaded()["shows"].values() for x in v]
        self.cb_movie["values"] = sorted({m for m, _ in shows if m})
        halls = {c for _, c in shows if c} | self.book.names(self.site_no())
        # 2026-12-18 깅이: 일반관은 예매 안 함 → IMAX·4DX·SCREENX 관만 보여 주고, 다른 관이면 IMAX관으로
        halls = {n for n in halls if SPECIAL_HALL.search(n)} or {"IMAX관"}
        self.cb_screen["values"] = sorted(halls, key=lambda n: (
            int("".join(takewhile(str.isdigit, n)) or 0) or 99, n))
        if not SPECIAL_HALL.search(self.screen.get()):
            self.screen.set(next((n for n in self.cb_screen["values"] if "IMAX" in n.upper()), "IMAX관"))
        self.draw_dates()

    def draw_dates(self):
        for w in self.date_box.winfo_children():
            w.destroy()
        self.date_vars = {}
        data, kw = self.loaded(), self.movie.get().strip()
        today = datetime.date.today().strftime("%Y%m%d")
        days = sorted({d for d in data["dates"] if d >= today} | self.picked)
        if not days:
            ttk.Label(self.date_box, text="[불러오기]를 누르면 날짜가 나와요.", style="CardSub.TLabel").grid()
        for i, d in enumerate(days):
            v = tk.BooleanVar(value=d in self.picked)
            self.date_vars[d] = v
            star = " ★" if kw and any(kw in m for m, _ in data["shows"].get(d, [])) else ""
            ttk.Checkbutton(self.date_box, text=self.gui.fmt_date(d) + star, variable=v, style="Card.TCheckbutton",
                            command=lambda d=d, v=v: self.pick(d, v.get())).grid(
                row=i // 6, column=i % 6, sticky="w", padx=(0, 8))
        self.adder = U.date_adder(self.date_box, len(days) // 6 + 1, self.add_days)

    def add_days(self, days):
        self.picked.update(days)
        self.draw_dates()
        self.later()

    def pick(self, d, on):
        (self.picked.add if on else self.picked.discard)(d)
        self.later()

    def save_form(self):
        """화면에 적은 값을 그대로 저장 (비밀번호는 '이 PC에 저장'을 켰을 때만, 암호화해서)."""
        f = self.form()
        f["dates"] = sorted(f["dates"])
        keep = f["save_login"] and f["login_id"].strip()
        pw = f.pop("login_pw")
        try:
            f["login_pw_enc"] = self.gui.encrypt_pw(pw) if keep else ""
        except Exception:
            f["login_pw_enc"] = ""
        if not keep:
            f["login_id"] = ""
        self.app.settings["cgv_form"] = f
        self.app.save()

    def save_hall(self):
        hall, no = self.screen.get().strip(), self.site_no()
        if not hall or not no:
            messagebox.showwarning("관별 좌석", "극장과 상영관을 먼저 골라주세요.")
            return
        self.prefs.put(no, hall, {"seats_n": self.seats_n.get(), "rows": self.rows.get(), "block": self.block.get(),
                                  "center": self.center.get(), "center_first": self.center_first.get()})
        self.status.add(f"{self.site.get()} {hall}의 내 좌석으로 저장했어요. 이 관을 고르면 자동으로 채워져요.")

    def show_saved_map(self):
        """이 관의 배치를 불러온 적이 있으면 저장해 둔 것을 보여 준다."""
        self.map_lbl.configure(text=self.book.text(self.site_no(), self.screen.get()))

    def put_seats(self, h, keep_rows=False):
        if not (keep_rows and self.rows.get().strip()):
            self.rows.set(h["rows"])
        self.block.set(f"{h['block'][0]}-{h['block'][1]}")
        self.center.set(",".join(map(str, h["center"])))

    def got_map(self, res):
        """[좌석 배치 보기] 결과: 저장하고, 허용 좌석과 정중앙을 이 관의 가운데로 맞춘다."""
        self.book.put(res["site_no"], res["hall"], res["learned"], res["text"])
        self.map_lbl.configure(text=self.book.text(res["site_no"], res["hall"]))
        now = self.screen.get().strip()
        h = self.book.get(res["site_no"], res["hall"])
        if self.site_no() != res["site_no"] or not now or self.book.find(res["site_no"], now) != res["hall"]:
            self.status.add(f"{res['hall']} 좌석 배치를 저장했어요.")      # 그 사이 다른 관을 골랐다
        elif not h:
            self.status.add("좌석 배치를 저장했어요. 이 관은 가운데를 정하지 못했으니 배치를 보고 직접 적어주세요.")
        elif self.prefs.get(self.site_no(), now):
            self.status.add("좌석 배치를 저장했어요. 이 관은 저장해 둔 내 좌석을 그대로 써요.")
        else:
            self.put_seats(h, keep_rows=True)
            self.status.add("좌석 배치를 저장하고, 허용 좌석과 정중앙을 이 관의 가운데로 맞췄어요.")

    def on_prime(self):
        """'프라임존만 예매'를 누르면 열·번호·정중앙을 프라임존에 맞추고, 풀면 누르기 전 값으로 되돌린다."""
        prime = self.gui.prime_seats(self.site_no(), self.screen.get())
        if not prime:
            return
        seats = (self.rows, self.block, self.center)
        now = tuple(v.get() for v in seats)
        if self.prime_only.get():
            self.before_prime = (self.site_no(), self.screen.get(), now)
            new, msg = prime, f"좌석을 프라임존({prime[0][0]}~{prime[0][-1]}열 {prime[1]}번)에 맞췄어요."
        else:
            old, self.before_prime = self.before_prime, None
            if not old or old[:2] != (self.site_no(), self.screen.get()) or now != prime:
                return                  # 그 사이 다른 관을 골랐거나 직접 고친 값은 그대로 둔다
            new, msg = old[2], "좌석을 프라임존으로 맞추기 전 값으로 되돌렸어요."
        for v, x in zip(seats, new):
            v.set(x)
        if self.jobs.items():
            msg += " 감시 목록에 담아 둔 항목은 [고른 것 바꾸기]를 눌러야 바뀌어요."
        self.status.add(msg)

    def fill_seats(self):
        """고른 관의 좌석 값을 채우고, '프라임존만'이 켜져 있으면 프라임존으로 맞춘다."""
        self.fill_hall()
        self.before_prime = None
        if self.prime_only.get():
            self.on_prime()

    def fill_hall(self):
        """고른 관의 좌석 값을 채운다: 내가 저장한 것 → 학습된 추천값."""
        self.show_saved_map()
        mine = self.prefs.get(self.site_no(), self.screen.get().strip())
        if mine:
            for var, k in ((self.seats_n, "seats_n"), (self.rows, "rows"), (self.block, "block"),
                           (self.center, "center"), (self.center_first, "center_first")):
                var.set(mine[k])
            self.status.add(f"{self.screen.get()}에 저장해 둔 내 좌석을 채웠어요.")
            return
        h = self.book.get(self.site_no(), self.screen.get())
        if not h:
            if self.screen.get().strip():
                for var in (self.rows, self.block, self.center):        # 다른 관의 값이 남지 않게
                    var.set("")
                self.status.add("이 관은 추천값이 아직 없어요. [상영관 좌석 배치 보기]를 누르면 알아내서 채워요.")
            return
        self.put_seats(h)
        self.status.add(f"{self.screen.get()} 좌석 추천값을 채웠어요."
                        + (f" ({h['note']})" if h.get("note") else ""))

    # ----- 하위 프로세스 -----
    def spawn(self, mode, job):
        if self.proc and self.proc.poll() is None:
            return False
        self.dir().mkdir(parents=True, exist_ok=True)
        # PYINSTALLER_RESET_ENVIRONMENT: exe가 하위 프로세스를 띄우면 원래는 부모가 풀어 둔 임시 폴더(_MEI)를 같이 쓴다.
        # 그러면 풍뎅이 창을 껐다 켤 때 그 폴더가 지워져서, 계속 돌던 CGV가 나중에 처음 쓰는 모듈을 못 불러온다.
        # (2026-12-08 09:25 자리를 잡았는데 텔레그램이 'unknown encoding: idna'로 실패 → 알림 없이 3분 뒤 놓침)
        env = dict(os.environ, PYTHONUNBUFFERED="1", PYTHONIOENCODING="utf-8", PYINSTALLER_RESET_ENVIRONMENT="1")
        try:
            self.proc = subprocess.Popen(child_cmd(self.dir()), cwd=str(self.dir()), env=env, stdin=subprocess.PIPE,
                                         stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                         creationflags=0x08000000)  # CREATE_NO_WINDOW
            self.proc.stdin.write(json.dumps(dict(job, mode=mode)).encode("utf-8"))
            self.proc.stdin.close()
        except Exception as e:
            messagebox.showerror("CGV", f"실행하지 못했어요: {e}")
            return False
        self.mode = mode
        for b in (self.btn_load, self.btn_run, self.btn_map):
            b.configure(state="disabled")
        self.btn_stop.configure(state="normal")
        self.pill.set("감시 중" if mode == "run" else "불러오는 중", "run")
        self.status.add("크롬을 여는 중…")
        threading.Thread(target=self.reader, args=(self.proc,), daemon=True).start()
        return True

    def load(self):
        self.spawn("catalog", {"site_no": self.site_no()})

    def show_map(self):
        no = self.site_no()
        if not no or not self.screen.get().strip():
            messagebox.showwarning("CGV", "극장과 상영관을 먼저 골라주세요.")
            return
        self.spawn("seatmap", {"site_no": no, "screen": self.screen.get().strip()})

    def form(self):
        return {"site_no": self.site_no(), "theater_name": self.site.get(), "dates": set(self.picked),
                "movie_keyword": self.movie.get(), "screen_keyword": self.screen.get(),
                "tiers": [(self.time_from.get(), self.time_to.get())], "seats_n": self.seats_n.get(),
                "after_on": self.after_on.get(), "after_time": self.after_time.get(),
                "night_on": self.night_on.get(), "night_from": self.night_from.get(), "night_to": self.night_to.get(),
                "row_priority": self.rows.get(), "center_block": self.block.get(), "center_seats": self.center.get(),
                "center_first": self.center_first.get(), "date_before_seat": self.date_first.get(),
                "prime_only": self.prime_only.get(),
                "beep_on": self.beep.get(), "max_bookings": self.maxb.get(), "poll_sec": self.poll_sec.get(),
                "login_id": self.uid.get(), "login_pw": self.pw.get(), "save_login": self.save_login.get(),
                "voucher": self.voucher.get(), "late_on": self.late_on.get(), "late_min": self.late_min.get()}

    LOGIN_KEYS = ("login_id", "login_pw", "save_login", "voucher", "late_on", "late_min")   # 목록 항목마다 두지 않고 화면 값을 함께 쓰는 것

    def job_form(self):
        """지금 화면의 설정을 목록에 담을 모양으로 (로그인 정보는 뺌). 잘못된 값이면 알리고 None."""
        try:
            self.gui.build_settings(self.form(), self.loaded()["dates"], [])
        except ValueError as e:
            messagebox.showwarning("설정 확인", str(e))
            return None
        f = {k: v for k, v in self.form().items() if k not in self.LOGIN_KEYS}
        f.update(dates=sorted(f["dates"]), tiers=[list(t) for t in f["tiers"]], known=self.loaded()["dates"],
                 region=self.region.get())
        return f

    def job_name(self, f):
        return (f"{f['theater_name']} · {f['movie_keyword']} · {f['screen_keyword'] or '전체 관'} · "
                + ", ".join(self.gui.fmt_date(d) for d in f["dates"])
                + self.gui.after_text(f) + self.gui.night_text(f))

    def job_detail(self, f):
        """상세 정보 창에 보여 줄 내용."""
        warns = []
        try:
            self.gui.build_settings(dict(f, dates=set(f["dates"]), login_id="", login_pw="", save_login=False), [], [])
        except ValueError as e:
            warns.append(f"이대로는 감시를 시작할 수 없어요: {e}")
        shows = self.cat.get("by_site", {}).get(f["site_no"], {}).get("shows", {})
        titles = {m for v in shows.values() for m, _ in v if m}
        hall = f["screen_keyword"].strip()
        movie = D.movie_rows(f, titles, warns)
        time = D.tier_lines(f, warns) + D.after_rows(f) + D.night_rows(f)
        time.append(("여러 자리면", "앞 날짜를 좌석보다 먼저" if f["date_before_seat"] else "좋은 좌석을 먼저 (날짜는 그다음)"))
        n = str(f["max_bookings"]).strip()
        if n == "0":
            warns.append("결제 건수가 0(계속)이라, 결제를 마쳐도 이 항목을 계속 예매하려고 해요. 한 번만 예매하려면 1로 바꾸세요.")
        return [("극장 · 날짜", [("극장", f"{f.get('region', '')} {f['theater_name']}".strip())] + D.date_rows(f, warns)),
                ("영화 · 상영관", movie + [("상영관", hall or "전체 관")]),
                ("시간", time),
                ("좌석", D.seat_rows(f, f["row_priority"], f["center_block"], f["center_seats"], warns,
                                   self.book.get(f["site_no"], hall))
                 + [("프라임존만", "켜짐 (프라임존이 있는 관에서, 위 열·번호 안의 프라임존 자리만)" if f.get("prime_only") else "꺼짐")]),
                ("결제 · 감시", [("결제", "IMAX 영화관람권으로 결제까지 (0원일 때만, 안 되면 토스 QR)" if self.voucher.get()
                              else "자리를 잡고 토스 QR을 텔레그램으로 보내요. 결제는 직접"),
                             ("끝나는 때", "끝내지 않고 계속" if n == "0" else f"결제 {n}건이면 이 항목 끝"),
                             ("감시 간격", f"{f['poll_sec']}초"),
                             ("잡는 마감", f"상영 {self.late_min.get() if self.late_on.get() else 30}분 전까지"), ("소리 알림", "켜짐" if f["beep_on"] else "꺼짐")])], warns

    def after_note(self):
        if self.jobs.items():
            self.status.add("감시 목록에 담아 둔 항목은 [고른 것 바꾸기]를 눌러야 '이후만 예매'가 바뀌어요.")

    def put_time(self, tiers):
        lo, hi = self.gui.one_time(tiers)
        self.time_from.set(lo)
        self.time_to.set(hi)

    def put_form(self, f):
        """목록의 설정을 화면으로."""
        self.after_on.set(f.get("after_on", False))
        self.after_time.set(f.get("after_time") or "13:00")
        self.night_on.set(f.get("night_on", True))
        self.night_from.set(f.get("night_from") or "00:00")
        self.night_to.set(f.get("night_to") or "06:00")
        self.region.set(f.get("region", ""))
        self.site.set(f["theater_name"])
        self.saved.update(theater_name=f["theater_name"], site_no=f["site_no"])
        self.site_values()
        self.picked = set(f["dates"])
        for var, k in ((self.movie, "movie_keyword"), (self.screen, "screen_keyword"), (self.seats_n, "seats_n"),
                       (self.rows, "row_priority"), (self.block, "center_block"), (self.center, "center_seats"),
                       (self.center_first, "center_first"), (self.date_first, "date_before_seat"),
                       (self.beep, "beep_on"), (self.maxb, "max_bookings"), (self.poll_sec, "poll_sec")):
            var.set(f[k])
        self.prime_only.set(f.get("prime_only", False))
        self.put_time(f["tiers"])
        self.on_site()
        self.show_saved_map()

    def run(self):
        login = {k: v for k, v in self.form().items() if k in self.LOGIN_KEYS}
        forms = self.jobs.items()
        jobs = []
        try:
            for f in forms or [dict(self.form(), known=self.loaded()["dates"])]:
                f = dict(f, **login)
                f["dates"] = set(f["dates"])
                try:
                    jobs.append(self.gui.build_settings(f, f.get("known", []), self.saved.get("signal_dates", [])))
                except ValueError as e:
                    raise ValueError(f"[{self.job_name(dict(f, dates=sorted(f['dates'])))}]\n{e}" if forms else str(e))
        except ValueError as e:
            messagebox.showwarning("설정 확인", str(e))
            return
        self.spawn("run", {"settings": jobs[0], "jobs": jobs})

    def got(self, res):
        """[불러오기]·[좌석 배치 보기] 결과."""
        if res.get("error"):
            self.status.add("못 불러왔어요: " + res["error"])
            return
        if "text" in res:
            self.got_map(res)
            return
        by = self.cat.get("by_site", {})
        if res["site_no"]:
            by[res["site_no"]] = {"dates": res["dates"], "shows": res["shows"]}
        self.cat = {"regions": res["regions"], "sites": res["sites"], "by_site": by}
        try:
            (self.dir() / "cgv_catalog.json").write_text(json.dumps(self.cat, ensure_ascii=False), encoding="utf-8")
        except OSError:
            pass
        self.fill_lists()
        self.status.add(f"불러왔어요. 날짜 {len(res['dates'])}개" if res["site_no"]
                        else "극장 목록을 불러왔어요. 극장을 고르고 다시 눌러 주세요.")

    def reader(self, proc):
        """줄바꿈 줄과  덮어쓰는 상태 줄을 나눠 읽는다."""
        buf = b""
        while True:
            ch = proc.stdout.read(1)
            if not ch:
                break
            if ch in (b"\n", b"\r"):
                line = buf.decode("utf-8", "replace").rstrip()
                buf = b""
                if line:
                    self.q.put(("line", line))
            else:
                buf += ch
        if buf.strip():
            self.q.put(("line", buf.decode("utf-8", "replace")))
        self.q.put(("exit", proc.wait()))

    def stop(self):
        if self.proc and self.proc.poll() is None:
            subprocess.run(["taskkill", "/PID", str(self.proc.pid), "/T", "/F"],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=0x08000000)
            self.status.add("멈췄어요.")

    def poll(self):
        try:
            while not self.q.empty():
                kind, val = self.q.get()
                if kind == "line":
                    if val.startswith(MARK):
                        self.got(json.loads(val[len(MARK):]))
                        continue
                    self.status.add(val)
                    if "결제" in val and ("QR" in val or "완료" in val):
                        self.pill.set("결제 확인!", "ok")
                elif kind == "exit":
                    for b in (self.btn_load, self.btn_run, self.btn_map):
                        b.configure(state="normal")
                    self.btn_stop.configure(state="disabled")
                    self.pill.set("꺼짐" if self.mode == "run" else "대기", "idle")
        except Exception as e:
            self.status.add(f"화면 오류: {e}")
        finally:
            self.after(150, self.poll)

    def shutdown(self):
        """풍뎅이를 끌 때는 묻지 않고 CGV(크롬 포함)도 같이 끈다.
        남겨 두면 창 없이 계속 돌아서, 다시 켤 때 '이미 실행 중'이 떠요."""
        self.stop()
