"""메가박스 탭: 극장·날짜·영화·관·시간·좌석을 고르면 열릴 때까지 감시하고 좌석을 고른다. 결제는 직접."""
import datetime
import json
import queue
import tkinter as tk
from pathlib import Path
from tkinter import messagebox, ttk

import cgv_gui
import job_detail as D
import mega_core as core
import ui_common as U

# 처음 한 번 감시 목록에 넣을 때 쓰는 값. 관별 추천값은 mega_seats.json (2026-11-29 실제 좌석 화면)
DOLBY = "DOLBY CINEMA [Laser]"
NYJ = "남양주현대아울렛스페이스원"
LEARNED = {"1351": {DOLBY: {"rows": "IHGJKF", "block": "9-16", "center": "12,13"}},
           "0019": {DOLBY: {"rows": "HGFIJE", "block": "7-18", "center": "12,13"}}}
DEFAULT = {"region": "서울", "theater_name": "코엑스", "site_no": "1351", "dates": ["20261205"],
           "movie_keyword": "듄", "screen_keyword": "DOLBY CINEMA [Laser]", "anchor": "13:00",
           "tiers": [["12:00", "14:00"], ["14:01", ""], ["", ""]], "seats_n": "2", "rows": "IHGJKF", "block": "9-16",
           "center": "12,13", "center_first": True, "poll_sec": "1.5", "voucher": True, "phone": "",
           "date_before_seat": True, "per_site": True}


def first_jobs(form):
    """처음 한 번 감시 목록에 넣어 둘 것: 듄 12/5 코엑스·남양주 돌비."""
    coex = {k: v for k, v in dict(DEFAULT, **form).items() if k not in SHARED}
    coex.update(region="서울", theater_name="코엑스", site_no="1351", dates=["20261205"], movie_keyword="듄",
                screen_keyword=DOLBY)
    coex.pop("exclude", None)
    return [coex, dict(coex, region="경기", theater_name=NYJ, site_no="0019", **LEARNED["0019"][DOLBY])]


SHARED = ("voucher", "phone", "poll_sec", "per_site")       # 감시 목록의 항목마다 두지 않고 화면 값 하나를 함께 쓰는 것


def build(f):
    """화면 값을 확인해서 감시 설정으로. 잘못되면 ValueError."""
    if not f["site_no"]:
        raise ValueError("극장을 골라주세요. (목록이 비어 있으면 [불러오기] 먼저)")
    today = datetime.date.today().strftime("%Y%m%d")
    dates = sorted(d for d in f["dates"] if d >= today)
    if not dates:
        raise ValueError("날짜를 하나 이상 골라주세요.")
    if not f["movie_keyword"].strip():
        raise ValueError("영화 제목을 적어주세요.")
    tiers = []
    for lo, hi in f["tiers"]:
        lo, hi = cgv_gui.parse_hhmm(lo), cgv_gui.parse_hhmm(hi)
        if lo or hi:
            tiers.append((lo or "0000", hi or "2959"))
    tiers = cgv_gui.only_after(tiers, f)
    if not tiers:
        raise ValueError("시간대를 하나 이상 적어주세요.")
    anchor = cgv_gui.parse_hhmm(f["anchor"])
    phone = "".join(ch for ch in f.get("phone", "") if ch.isdigit())
    if f.get("voucher") and not (len(phone) in (10, 11) and phone.startswith("01")):
        raise ValueError("스토어 교환권으로 결제하려면 현금영수증 휴대폰 번호를 적어주세요.")
    try:
        poll, n = float(f["poll_sec"]), int(f["seats_n"])
    except ValueError:
        raise ValueError("감시 간격과 연석 수는 숫자로 적어주세요.")
    if poll < 0.5 or not 1 <= n <= 8:
        raise ValueError("감시 간격은 0.5초 이상, 연석 수는 1~8로 적어주세요.")
    seat = {}
    rows = "".join(ch for ch in f["rows"].upper() if ch.isalpha())
    if rows:
        try:
            a, b = (int(x) for x in f["block"].replace("~", "-").split("-"))
            center = [int(x) for x in f["center"].replace(" ", "").split(",") if x]
        except ValueError:
            raise ValueError("허용 좌석은 9-16, 정중앙 좌석은 12,13처럼 적어주세요.")
        if not center:
            raise ValueError("정중앙 좌석 번호를 적어주세요. 예) 12,13")
        seat = {"rows": rows, "block": [min(a, b), max(a, b)], "center": center, "center_first": bool(f["center_first"])}
    return {"site_no": f["site_no"], "theater_name": f["theater_name"], "dates": dates,
            "movie_keyword": f["movie_keyword"].strip(), "screen_keyword": f["screen_keyword"].strip(),
            "voucher": bool(f.get("voucher")), "phone": phone,
            "tiers": tiers, "anchor": anchor, "seats_n": n, "seat": seat, "center_first": bool(f["center_first"]),
            "date_first": bool(f.get("date_before_seat", True))}, poll


class MegaTab(ttk.Frame):
    def __init__(self, master, app):
        super().__init__(master, style="Bg.TFrame")
        self.app = app
        self.q = queue.Queue()
        self.worker = None
        self.prefs = U.SeatPrefs(app, "mega")
        self.cat = self.read_cat()
        try:        # 미리 분석해 둔 관별 좌석
            halls = json.loads((Path(__file__).resolve().parent / "mega_seats.json").read_text(encoding="utf-8"))
        except Exception:
            halls = {}
        self.book = U.HallBook(app, "mega_halls", halls)
        f = dict(DEFAULT, **(app.settings.get("mega_form") or {}))
        if not app.settings.get("mega_seeded"):
            app.settings["mega_seeded"] = True
            if not app.settings.get("mega_jobs"):
                app.settings["mega_jobs"] = first_jobs(app.settings.get("mega_form") or {})
            app.save()
        today = datetime.date.today().strftime("%Y%m%d")
        self.picked = {d for d in f["dates"] if d >= today}
        self.cur_site = (f["theater_name"], f["site_no"])

        U.page_header(self, "메가박스 자동 감시",
                      "회차가 열리거나 취소표가 나오면 좌석을 고르고 텔레그램으로 알려요. 봇 확인이 있는 영화의 [다음]은 직접 누르세요.")
        body = ttk.Frame(self, style="Bg.TFrame")
        body.pack(fill="both", expand=True)
        r = U.Card(body, "실행").pack(side="right", fill="y", padx=(12, 0))
        self.pill = U.StatusPill(r, "대기")
        self.pill.pack(anchor="w", pady=(0, 12))
        self.btn_load = ttk.Button(r, text="불러오기 (극장·날짜·영화)", command=self.load, width=24)
        self.btn_start = ttk.Button(r, text="▶  로그인 · 감시 시작", command=self.start, style="Accent.TButton", width=24)
        self.btn_stop = ttk.Button(r, text="멈추기", command=self.stop, state="disabled", width=24)
        for b in (self.btn_load, self.btn_start, self.btn_stop):
            b.pack(fill="x", pady=4)
        ttk.Separator(r).pack(fill="x", pady=10)
        self.log = U.StatusLine(r)
        self.log.pack(anchor="w")
        ttk.Label(r, text="[불러오기]를 누르면 메가박스 창이 열려요.\n\n감시를 시작하면 저장한 아이디로 로그인해요. "
                          "보안 확인이 뜨면 창에서 직접 하세요.",
                  style="CardSub.TLabel", wraplength=230, justify="left").pack(side="bottom", anchor="w")

        area = U.ScrollArea(body)
        area.pack(side="left", fill="both", expand=True)
        self.form_ui(area.inner, f)
        self.fill_lists()
        self.show_saved_map()
        self.later = U.autosave(self, [self.region, self.site, self.movie, self.screen, self.anchor, self.seats_n,
                                       self.after_on, self.after_time,
                                       self.rows, self.block, self.center, self.center_first, self.date_first, self.poll_sec,
                                       self.voucher, self.phone, self.per_site]
                                + [v for t in self.tiers for v in t], self.save)
        self.after(200, self.poll)

    def dir(self):
        return Path(self.app.settings["mega_dir"])

    def read_cat(self):
        try:
            cat = json.loads((self.dir() / "mega_catalog.json").read_text(encoding="utf-8"))
        except Exception:
            cat = {}
        if not cat.get("areas") or not cat.get("sites"):
            # 아직 [불러오기]를 안 한 PC: 함께 넣어 둔 지역·극장 목록(2026-11-30)으로 고를 수 있게
            try:
                cat.update(json.loads((Path(__file__).resolve().parent / "mega_theaters.json")
                                      .read_text(encoding="utf-8")))
            except Exception:
                pass
        return cat

    # ----- 화면 -----
    def form_ui(self, p, f):
        def card(title, sub=None):
            c = U.Card(p, title, sub, pad=12).pack(fill="x", pady=(0, 10))
            g = ttk.Frame(c, style="Panel.TFrame")
            g.pack(fill="x", pady=(6, 0))
            return g

        def lab(g, text, row, col=0, sub=False):
            ttk.Label(g, text=text, style="CardSub.TLabel" if sub else "Card.TLabel").grid(
                row=row, column=col, sticky="w", padx=(0, 8), pady=3)

        g = card("극장")
        self.region, self.site = tk.StringVar(value=f["region"]), tk.StringVar(value=f["theater_name"])
        self.cb_region = ttk.Combobox(g, textvariable=self.region, state="readonly", width=16)
        self.cb_site = ttk.Combobox(g, textvariable=self.site, state="readonly", width=26)
        self.cb_region.grid(row=0, column=0, padx=(0, 8))
        self.cb_site.grid(row=0, column=1)
        self.cb_region.bind("<<ComboboxSelected>>", lambda e: self.on_region())
        self.cb_site.bind("<<ComboboxSelected>>", lambda e: (self.on_site(), self.fill_seats()))

        self.date_box = card("날짜", "여러 개 고를 수 있어요. ★ = 고른 영화의 상영이 있는 날")

        g = card("영화 · 상영관")
        self.movie, self.screen = tk.StringVar(value=f["movie_keyword"]), tk.StringVar(value=f["screen_keyword"])
        lab(g, "영화 제목", 0)
        self.cb_movie = ttk.Combobox(g, textvariable=self.movie, width=34)
        self.cb_movie.grid(row=0, column=1, sticky="w")
        lab(g, "일부만 써도 돼요. 개봉 전이면 직접 입력", 0, 2, True)
        lab(g, "상영관", 1)
        self.cb_screen = ttk.Combobox(g, textvariable=self.screen, width=34)
        self.cb_screen.grid(row=1, column=1, sticky="w")
        lab(g, "관을 고르면 좌석 추천값을 채워요. 비우면 전체", 1, 2, True)
        self.cb_screen.bind("<<ComboboxSelected>>", lambda e: self.fill_seats())
        for ev in ("<<ComboboxSelected>>", "<FocusOut>"):
            self.cb_movie.bind(ev, lambda e: self.draw_dates())

        g = card("시간대 우선순위", "회차 시작 시각. 끝을 비우면 마지막 회차까지, 목록 밖 시간은 예매하지 않아요.")
        self.tiers = []
        for i in range(3):
            lo, hi = f["tiers"][i] if i < len(f["tiers"]) else ("", "")
            a, b = tk.StringVar(value=lo), tk.StringVar(value=hi)
            lab(g, f"{i + 1}순위", i)
            ttk.Entry(g, textvariable=a, width=8).grid(row=i, column=1, pady=2)
            lab(g, "  ~", i, 2)
            ttk.Entry(g, textvariable=b, width=8).grid(row=i, column=3)
            self.tiers.append((a, b))
        self.anchor = tk.StringVar(value=f["anchor"])
        lab(g, "기준 시각", 3)
        ttk.Entry(g, textvariable=self.anchor, width=8).grid(row=3, column=1, pady=2)
        lab(g, "   같은 순위·같은 날짜면 이 시각에 가까운 회차부터", 3, 4, True)
        self.after_on, self.after_time = U.after_row(g, 4, f, self.after_note)

        g = card("좌석", "열을 비우면 좌석 배치를 보고 가운데를 자동으로 골라요.")
        self.seats_n, self.rows = tk.StringVar(value=f["seats_n"]), tk.StringVar(value=f["rows"])
        self.block, self.center = tk.StringVar(value=f["block"]), tk.StringVar(value=f["center"])
        self.center_first = tk.BooleanVar(value=f["center_first"])
        self.date_first = tk.BooleanVar(value=f.get("date_before_seat", True))
        lab(g, "연석 수", 0)
        ttk.Spinbox(g, from_=1, to=8, textvariable=self.seats_n, width=6).grid(row=0, column=1, sticky="w")
        for i, (t, v, h) in enumerate([("열 우선순위", self.rows, "앞이 1순위. 예: IHGJKF"),
                                       ("허용 좌석 번호", self.block, "예: 9-16"),
                                       ("정중앙 좌석", self.center, "예: 12,13")], 1):
            lab(g, t, i)
            ttk.Entry(g, textvariable=v, width=18).grid(row=i, column=1, sticky="w")
            lab(g, "  " + h, i, 2, True)
        ttk.Checkbutton(g, text="정중앙 자리를 열 순서보다 먼저 (끄면 열 순서가 먼저)", variable=self.center_first,
                        style="Card.TCheckbutton").grid(row=4, column=0, columnspan=4, sticky="w", pady=2)
        ttk.Checkbutton(g, text="같은 시간 순위면 좌석보다 앞 날짜를 먼저 (끄면 좌석을 견줘 보느라 몇 초 더 걸려요)",
                        variable=self.date_first, style="Card.TCheckbutton").grid(
            row=5, column=0, columnspan=4, sticky="w", pady=2)
        self.btn_map = ttk.Button(g, text="상영관 좌석 배치 보기", command=self.show_map)
        self.btn_map.grid(row=6, column=0, columnspan=2, sticky="w", pady=(6, 0))
        ttk.Button(g, text="이 관의 내 좌석으로 저장", command=self.save_hall).grid(
            row=6, column=2, columnspan=2, sticky="w", padx=(8, 0), pady=(6, 0))
        self.map_lbl = ttk.Label(g, style="CardSub.TLabel", font=("Consolas", 9), justify="left")
        self.map_lbl.grid(row=7, column=0, columnspan=4, sticky="w")

        g = card("함께 감시할 목록", "비워 두면 위 설정 하나만, 담아 두면 담은 것을 모두 감시해요. 위쪽이 먼저예요.")
        self.jobs = U.JobList(g, self.app, "mega_jobs", self.job_form, self.put_form, self.job_name,
                              self.job_detail)
        self.jobs.grid(row=0, column=0, sticky="we")
        g.columnconfigure(0, weight=1)
        self.per_site = tk.BooleanVar(value=f["per_site"])
        ttk.Checkbutton(g, text="한 극장에서 하나 예매하면 그 극장은 더 예매하지 않기 (껐다 켜도 기억)", variable=self.per_site,
                        style="Card.TCheckbutton").grid(row=1, column=0, sticky="w", pady=(6, 0))
        row = ttk.Frame(g, style="Panel.TFrame")
        row.grid(row=2, column=0, sticky="w", pady=(4, 0))
        self.booked_lbl = ttk.Label(row, style="CardSub.TLabel", wraplength=560, justify="left")
        self.booked_lbl.pack(side="left")
        self.btn_forget = ttk.Button(row, text="예매 기록 지우기", command=self.forget)
        self.show_booked()

        g = card("결제", "켜면 자리를 잡은 뒤 스토어 교환권을 인원수만큼 적용하고, 최종 금액이 0원일 때만 결제까지 마쳐요. "
                       "교환권이 모자라거나 금액이 남으면 결제 화면에서 멈추고 알려요.")
        self.voucher = tk.BooleanVar(value=f["voucher"])
        self.phone = tk.StringVar(value=f["phone"])
        ttk.Checkbutton(g, text="스토어 교환권으로 결제까지 자동 (취소/환불 정책 동의 포함)", variable=self.voucher,
                        style="Card.TCheckbutton").grid(row=0, column=0, columnspan=3, sticky="w", pady=2)
        lab(g, "현금영수증 휴대폰", 1)
        ttk.Entry(g, textvariable=self.phone, width=18).grid(row=1, column=1, sticky="w")
        lab(g, "  개인소득공제용 즉시발급. 이 PC에만 저장", 1, 2, True)

        g = card("메가박스 로그인")
        self.login = U.LoginFields(g, 0, self.app, "mega", "메가박스 아이디. 네이버·카카오 로그인은 창에서 직접 하세요.")

        g = card("기타")
        self.poll_sec = tk.StringVar(value=f["poll_sec"])
        lab(g, "감시 간격(초)", 0)
        ttk.Spinbox(g, from_=0.5, to=60, increment=0.5, textvariable=self.poll_sec, width=6).grid(row=0, column=1, sticky="w")
        lab(g, "  너무 짧으면 메가박스가 막을 수 있어요 (권장 1~3초)", 0, 2, True)

    # ----- 목록 -----
    def site_no(self):
        code = next((c for c, n in self.cat.get("areas", []) if n == self.region.get()), None)
        no = next((b for a, b, n in self.cat.get("sites", []) if n == self.site.get() and code in (None, a)), None)
        return no or (self.cur_site[1] if self.site.get() == self.cur_site[0] else None)

    def fill_lists(self):
        self.cb_region["values"] = [n for _, n in self.cat.get("areas", [])]
        self.site_values()
        self.on_site()

    def site_values(self):
        code = next((c for c, n in self.cat.get("areas", []) if n == self.region.get()), None)
        names = [n for a, _, n in self.cat.get("sites", []) if a == code]
        self.cb_site["values"] = names
        return names

    def on_region(self):
        names = self.site_values()
        if names and self.site.get() not in names:
            self.site.set(names[0])
        self.on_site()
        self.fill_seats()

    def loaded(self):
        return self.cat.get("by_site", {}).get(self.site_no() or "", {"dates": [], "shows": {}})

    def on_site(self):
        shows = [x for v in self.loaded()["shows"].values() for x in v]
        self.cb_movie["values"] = sorted({m for m, _ in shows} | set(self.cat.get("movies", [])))
        no = self.site_no() or ""
        mine = self.app.settings.get("seat_prefs", {}).get("mega", {}).get(no, {})
        self.cb_screen["values"] = [""] + sorted({h for _, h in shows} | self.book.names(no) | set(mine))
        self.draw_dates()

    def draw_dates(self):
        for w in self.date_box.winfo_children():
            w.destroy()
        data, kw = self.loaded(), self.movie.get().strip()
        today = datetime.date.today()
        days = {d for d in data["dates"] if d >= today.strftime("%Y%m%d")} | self.picked
        if not data["dates"]:       # 아직 안 불러왔어도 2주치는 고를 수 있게
            days |= {(today + datetime.timedelta(days=i)).strftime("%Y%m%d") for i in range(14)}
        for i, d in enumerate(sorted(days)):
            v = tk.BooleanVar(value=d in self.picked)
            star = " ★" if kw and any(kw in m for m, _ in data["shows"].get(d, [])) else ""
            c = ttk.Checkbutton(self.date_box, text=cgv_gui.fmt_date(d) + star, variable=v, style="Card.TCheckbutton",
                                command=lambda d=d, v=v: self.pick(d, v.get()))
            c.var = v
            c.grid(row=i // 6, column=i % 6, sticky="w", padx=(0, 8))
        self.adder = U.date_adder(self.date_box, len(days) // 6 + 1, self.add_days)

    def add_days(self, days):
        self.picked.update(days)
        self.draw_dates()
        self.later()

    def pick(self, d, on):
        (self.picked.add if on else self.picked.discard)(d)
        self.later()

    # ----- 관별 좌석 -----
    def save_hall(self):
        hall, no = self.screen.get().strip(), self.site_no()
        if not hall or not no:
            messagebox.showwarning("관별 좌석", "극장과 상영관을 먼저 골라주세요.")
            return
        self.prefs.put(no, hall, {"seats_n": self.seats_n.get(), "rows": self.rows.get(), "block": self.block.get(),
                                  "center": self.center.get(), "center_first": self.center_first.get()})
        self.log.add(f"{self.site.get()} {hall}의 내 좌석으로 저장했어요. 이 관을 고르면 자동으로 채워져요.")

    def show_saved_map(self):
        """이 관의 배치를 불러온 적이 있으면 저장해 둔 것을 보여 준다."""
        self.map_lbl.configure(text=self.book.text(self.site_no(), self.screen.get()))

    def show_map(self):
        no, hall = self.site_no(), self.screen.get().strip()
        if not no or not hall:
            messagebox.showwarning("메가박스", "극장과 상영관을 먼저 골라주세요.")
            return
        self.ensure_worker()
        self.busy(True)
        self.btn_stop.configure(state="normal")
        self.pill.set("불러오는 중", "run")
        self.log.add("좌석 배치를 불러오는 중… (보기만 하고 자리는 고르지 않아요)")
        uid, pw = self.login.save()
        self.worker.cmds.put(("seatmap", {"site_no": no, "screen": hall, "id": uid, "pw": pw}))

    def got_map(self, res):
        """[좌석 배치 보기] 결과."""
        self.book.put(res["site_no"], res["hall"], res["learned"], res["text"])
        self.map_lbl.configure(text=self.book.text(res["site_no"], res["hall"]))
        now = self.screen.get().strip()
        if self.site_no() != res["site_no"] or not now or self.book.find(res["site_no"], now) != res["hall"]:
            self.log.add(f"{res['hall']} 좌석 배치를 저장했어요.")      # 그 사이 다른 관을 골랐다
        elif not res["learned"]:
            self.log.add("좌석 배치를 저장했어요. 이 관은 가운데를 정하지 못했으니 배치를 보고 직접 적어주세요.")
        elif self.prefs.get(self.site_no(), now):
            self.log.add("좌석 배치를 저장했어요. 이 관은 저장해 둔 내 좌석을 그대로 써요.")
        else:
            self.put_seats(res["learned"], keep_rows=True)
            self.log.add("좌석 배치를 저장하고, 허용 좌석과 정중앙을 이 관의 가운데로 맞췄어요.")

    def put_seats(self, h, keep_rows=False):
        if not (keep_rows and self.rows.get().strip()):
            self.rows.set(h["rows"])
        self.block.set(f"{h['block'][0]}-{h['block'][1]}")
        self.center.set(",".join(map(str, h["center"])))

    def fill_seats(self):
        self.show_saved_map()
        hall, no = self.screen.get().strip(), self.site_no()
        mine = self.prefs.get(no, hall)
        if mine:
            for var, k in ((self.seats_n, "seats_n"), (self.rows, "rows"), (self.block, "block"),
                           (self.center, "center"), (self.center_first, "center_first")):
                var.set(mine[k])
            self.log.add(f"{hall}에 저장해 둔 내 좌석을 채웠어요.")
            return
        h = self.book.get(no, hall)
        if h:
            self.put_seats(h)
            self.log.add(f"{hall} 좌석 추천값을 채웠어요." + (f" ({h['note']})" if h.get("note") else ""))
            return
        for var in (self.rows, self.block, self.center):        # 다른 관의 값이 남지 않게
            var.set("")
        if hall:
            self.log.add("이 관은 추천값이 아직 없어요. [상영관 좌석 배치 보기]를 누르면 알아내서 채워요. 비워 두면 가운데를 자동으로 골라요.")

    # ----- 예매 기록 (극장마다 하나) -----
    def booked(self):
        return self.app.settings.setdefault("mega_booked", {})

    def show_booked(self):
        b = self.booked()
        self.booked_lbl.configure(text="예매한 극장: " + ", ".join(f"{v['theater']} ({v['what']})" for v in b.values())
                                  if b else "")
        if b:
            self.btn_forget.pack(side="left", padx=(8, 0))
        else:
            self.btn_forget.pack_forget()

    def forget(self):
        if messagebox.askyesno("예매 기록", "예매 기록을 지울까요?\n지우면 그 극장에서 다시 예매할 수 있어요. (실제 예매는 취소되지 않아요)"):
            self.booked().clear()
            self.app.save()
            self.show_booked()

    # ----- 설정 -----
    def form(self):
        return {"region": self.region.get(), "theater_name": self.site.get(), "site_no": self.site_no(),
                "dates": sorted(self.picked), "movie_keyword": self.movie.get(), "screen_keyword": self.screen.get(),
                "tiers": [[a.get(), b.get()] for a, b in self.tiers], "anchor": self.anchor.get(),
                "after_on": self.after_on.get(), "after_time": self.after_time.get(),
                "seats_n": self.seats_n.get(), "rows": self.rows.get(), "block": self.block.get(),
                "center": self.center.get(), "center_first": self.center_first.get(), "date_before_seat": self.date_first.get(),
                "poll_sec": self.poll_sec.get(),
                "voucher": self.voucher.get(), "phone": self.phone.get(), "per_site": self.per_site.get()}

    def save(self):
        self.app.settings["mega_form"] = self.form()
        self.app.save()

    def job_form(self):
        try:
            build(self.form())
        except ValueError as e:
            messagebox.showwarning("설정 확인", str(e))
            return None
        return {k: v for k, v in self.form().items() if k not in SHARED}

    def job_name(self, f):
        return (f"{f['theater_name']} · {f['movie_keyword']} · {f['screen_keyword'] or '전체 관'} · "
                + ", ".join(cgv_gui.fmt_date(d) for d in f["dates"])
                + cgv_gui.after_text(f))

    def job_detail(self, f):
        """상세 정보 창에 보여 줄 내용."""
        warns, now = [], self.form()
        try:
            build(dict(f, **{k: v for k, v in now.items() if k in SHARED}))
        except ValueError as e:
            warns.append(f"이대로는 감시를 시작할 수 없어요: {e}")
        booked = self.booked().get(f["site_no"])
        if booked and now["per_site"]:
            warns.append(f"이미 예매한 극장이라 감시에서 빠져요. ({booked['what']}) 다시 하려면 [예매 기록 지우기]")
        shows = self.cat.get("by_site", {}).get(f["site_no"], {}).get("shows", {})
        titles = set(self.cat.get("movies", [])) | {m for v in shows.values() for m, _ in v}
        learned = self.book.get(f["site_no"], f["screen_keyword"])
        movie = D.movie_rows(f, titles, warns)
        time = D.tier_lines(f, warns) + D.after_rows(f)
        time.append(("같은 순위면", "앞 날짜를 좌석보다 먼저" if f.get("date_before_seat", True)
                     else f"좋은 좌석을 먼저 (회차 {core.COMPARE_MAX}개까지 좌석을 견줘 봐요)"))
        time.append(("기준 시각", f"{f['anchor']} (그래도 같으면 이 시각에 가까운 회차부터)" if f["anchor"].strip()
                     else "없음 (그래도 같으면 이른 회차부터)"))
        phone = "".join(ch for ch in now["phone"] if ch.isdigit())
        pay = [("교환권 결제", f"켜짐: 스토어 교환권 {f['seats_n']}장, 최종 0원일 때만 결제까지" if now["voucher"]
                else "꺼짐: 자리를 잡으면 알려 주고 결제는 직접")]
        if now["voucher"]:
            pay.append(("현금영수증", f"끝 4자리 {phone[-4:]}" if phone else "비어 있음"))
        pay += [("극장마다 하나", "켜짐: 이 극장에서 하나 예매하면 더 예매하지 않아요" if now["per_site"]
                 else "꺼짐: 이 항목만 끝나고 같은 극장의 다른 항목은 계속 감시해요"),
                ("감시 간격", f"{now['poll_sec']}초")]
        return [("극장 · 날짜", [("극장", f"{f['region']} {f['theater_name']}")] + D.date_rows(f, warns)),
                ("영화 · 상영관", movie + [("상영관", f["screen_keyword"].strip() or "전체 관")]),
                ("시간", time),
                ("좌석", D.seat_rows(f, f["rows"], f["block"], f["center"], warns, learned, True)),
                ("결제 · 감시 (목록 전체에 똑같이 적용)", pay)], warns

    def after_note(self):
        if self.jobs.items():
            self.log.add("감시 목록에 담아 둔 항목은 [고른 것 바꾸기]를 눌러야 '이후만 예매'가 바뀌어요.")

    def put_form(self, f):
        self.date_first.set(f.get("date_before_seat", True))
        self.after_on.set(f.get("after_on", False))
        self.after_time.set(f.get("after_time") or "13:00")
        self.cur_site = (f["theater_name"], f["site_no"])
        self.region.set(f["region"])
        self.site.set(f["theater_name"])
        self.site_values()
        self.picked = set(f["dates"])
        for var, k in ((self.movie, "movie_keyword"), (self.screen, "screen_keyword"), (self.anchor, "anchor"),
                       (self.seats_n, "seats_n"), (self.rows, "rows"), (self.block, "block"), (self.center, "center"),
                       (self.center_first, "center_first")):
            var.set(f[k])
        for (a, b), (x, y) in zip(self.tiers, f["tiers"]):
            a.set(x)
            b.set(y)
        self.on_site()
        self.show_saved_map()

    # ----- 버튼 -----
    def ensure_worker(self):
        if self.worker is None:
            base = self.dir()
            base.mkdir(parents=True, exist_ok=True)
            core.BASE, core.PROFILE, core.LOG_FILE = base, base / "mega_profile", base / "감시기록.txt"
            self.worker = core.Worker(self)
            self.worker.start()

    def busy(self, on):
        for b in (self.btn_load, self.btn_start, self.btn_map):
            b.configure(state="disabled" if on else "normal")

    def load(self):
        self.ensure_worker()
        self.busy(True)
        self.pill.set("불러오는 중", "run")
        self.worker.cmds.put(("load", {"site_no": self.site_no()}))

    def start(self):
        jobs, poll = [], 1.5
        forms = self.jobs.items()
        shared = {k: v for k, v in self.form().items() if k in SHARED}
        for f in forms or [self.form()]:
            try:
                j, poll = build(dict(f, **shared))
                jobs.append(j)
            except ValueError as e:
                messagebox.showwarning("설정 확인", f"[{self.job_name(f)}]\n{e}" if forms else str(e))
                return
        if self.per_site.get():
            skip = [j for j in jobs if j["site_no"] in self.booked()]
            jobs = [j for j in jobs if j not in skip]
            if skip:
                names = ", ".join(sorted({j["theater_name"] for j in skip}))
                self.log.add(f"{names}은 이미 예매해서 빼고 감시해요.")
                if not jobs:
                    messagebox.showinfo("메가박스", f"{names}은 이미 예매했어요.\n다시 예매하려면 [예매 기록 지우기]를 누르세요.")
                    return
        uid, pw = self.login.save()
        self.save()
        self.ensure_worker()
        self.busy(True)
        self.btn_stop.configure(state="normal")
        self.pill.set("준비 중", "run")
        self.worker.cmds.put(("watch", {"jobs": jobs, "poll_sec": poll, "id": uid, "pw": pw,
                                        "per_site": self.per_site.get()}))

    def stop(self):
        if self.worker:
            self.worker.monitoring.clear()

    def got(self, res):
        by = self.cat.get("by_site", {})
        if res["site_no"]:
            by[res["site_no"]] = {"dates": res["dates"], "shows": res["shows"]}
        self.cat = {"areas": res["areas"], "sites": res["sites"], "movies": res["movies"], "by_site": by}
        try:
            (self.dir() / "mega_catalog.json").write_text(json.dumps(self.cat, ensure_ascii=False), encoding="utf-8")
        except OSError:
            pass
        self.fill_lists()
        self.log.add(f"불러왔어요. 극장 {len(res['sites'])}곳, 날짜 {len(res['dates'])}개")

    def poll(self):
        try:
            while not self.q.empty():
                kind, val = self.q.get()
                if kind in ("log", "status"):
                    self.log.add(val)
                elif kind == "state":
                    self.pill.set(*val)
                elif kind == "catalog":
                    self.got(val)
                elif kind == "hall":            # 감시하다 연 좌석 화면에서 알게 된 관. 미리 정해 둔 추천값은 바꾸지 않는다
                    built = self.book.builtin.get(val["site_no"], {}).get(val["hall"])
                    self.book.put(val["site_no"], val["hall"], None if built else val["learned"], val["text"])
                elif kind == "seatmap":
                    self.got_map(val)
                elif kind == "booked":
                    self.booked()[val["site_no"]] = val
                    self.app.save()
                    self.show_booked()
                elif kind == "stopped":
                    self.busy(False)
                    self.btn_stop.configure(state="disabled")
                    self.pill.set("대기", "idle")
                elif kind == "alert":
                    self.app.show_tab("mega")
                    self.app.root.deiconify()
                    self.app.root.lift()
                    self.after(10, lambda v=val: U.quiet_popup(self.app.root, "메가박스", v))   # 소리 없이
        except Exception as e:
            self.log.add(f"화면 오류: {e}")
        finally:
            self.after(200, self.poll)

    def shutdown(self):
        self.stop()
