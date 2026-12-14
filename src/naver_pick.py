"""네이버 예약 탭: 원하는 날짜·시간을 눌러서 고르는 칸. 누른 순서가 우선순위."""
import datetime
import tkinter as tk
from tkinter import ttk

import ui_common as U

WEEK = "월화수목금토일"
ON_BG, ON_FG = U.ACCENT, "#FFFFFF"
OFF_BG, OFF_FG = U.ACCENT_SOFT, U.TEXT
CIRCLED = "①②③④⑤⑥⑦⑧⑨⑩⑪⑫⑬⑭⑮⑯⑰⑱⑲⑳"


def _chip(parent, text, cmd, width=7):
    b = tk.Label(parent, text=text, width=width, background=OFF_BG, foreground=OFF_FG, cursor="hand2",
                 font=U.font(9, "medium"), padx=2, pady=4, highlightthickness=1,
                 highlightbackground=U.CHIP_LINE, highlightcolor=U.CHIP_LINE)
    b.bind("<Button-1>", lambda e: cmd())
    return b


class OrderPicker(ttk.Frame):
    """눌러서 고르는 칩 묶음. 누른 순서가 우선순위(①②…). var에는 '값, 값, …'으로 저장."""

    def __init__(self, master, var, items, cols, parse, fmt, any_word=None, width=7, select_all=False,
                 only_items=False, fallback=None):
        super().__init__(master, style="Panel.TFrame")
        self.var, self.items, self.parse, self.fmt, self.any_word = var, items, parse, fmt, any_word
        self.only_items, self.fallback = only_items, fallback
        self.order = []
        self.chips = {}
        grid = ttk.Frame(self, style="Panel.TFrame")
        grid.pack(anchor="w")
        for i, (key, label) in enumerate(items):
            c = _chip(grid, label, lambda k=key: self.toggle(k), width)
            c.grid(row=i // cols, column=i % cols, padx=2, pady=2, sticky="w")
            self.chips[key] = (c, label)
        bar = ttk.Frame(self, style="Panel.TFrame")
        bar.pack(anchor="w", fill="x", pady=(4, 0))
        self.any = tk.BooleanVar(value=False)
        if any_word:
            ttk.Checkbutton(bar, text=any_word, variable=self.any, style="Card.TCheckbutton",
                            command=self.write).pack(side="left", padx=(0, 10))
        if select_all:
            ttk.Button(bar, text="모두 선택", command=self.select_all).pack(side="left", padx=(0, 6))
        ttk.Button(bar, text="모두 지우기", command=self.clear).pack(side="left")
        self.summary = ttk.Label(self, text="", style="CardSub.TLabel", wraplength=520, justify="left")
        self.summary.pack(anchor="w", pady=(4, 0))
        self.read()

    def read(self):
        """저장된 글자(예: '12/4, 12/5' 또는 '16:00, 아무거나')를 화면 선택으로."""
        self.order, self.any.set(False)
        for part in self.var.get().replace("，", ",").split(","):
            part = part.strip()
            if not part:
                continue
            if self.any_word and part in ("아무거나", "*", "아무"):
                self.any.set(True)
                continue
            key = self.parse(part)
            if key is not None and key not in self.order:
                self.order.append(key)
        if self.only_items:
            # 목록(예: 예약 가능한 날짜) 밖에 저장돼 있던 값은 버린다. 다 버려져 비면 fallback(예: 12/18)을 고른다.
            keep = [k for k in self.order if k in self.chips]
            if keep != self.order:
                if not keep and self.fallback in self.chips:
                    keep = [self.fallback]
                self.order = keep
                self.write()
                return
        self.paint()

    def toggle(self, key):
        if key in self.order:
            self.order.remove(key)
        else:
            self.order.append(key)
        self.write()

    def select_all(self):
        """칩에 있는 시간을 전부 고른다. 이미 고른 순서(우선순위)는 그대로 두고, 나머지는 이른 시간부터 뒤에 붙인다.
        '그 밖의 아무 시간이나' 체크는 건드리지 않는다 (칩 밖 시간까지 넓히는 건 따로 고르게)."""
        for key, _ in self.items:
            if key not in self.order:
                self.order.append(key)
        self.write()

    def clear(self):
        self.order = []
        self.any.set(False)
        self.write()

    def write(self):
        parts = [self.fmt(k) for k in self.order]
        if self.any.get():
            parts.append("아무거나")
        self.var.set(", ".join(parts))
        self.paint()

    def paint(self):
        for key, (c, label) in self.chips.items():
            if key in self.order:
                n = self.order.index(key)
                c.configure(text=f"{CIRCLED[n] if n < len(CIRCLED) else n + 1} {label}", background=ON_BG,
                            foreground=ON_FG)
            else:
                c.configure(text=label, background=OFF_BG, foreground=OFF_FG)
        extra = [k for k in self.order if k not in self.chips]     # 칩 범위 밖에 저장돼 있던 값
        names = [self.fmt(k) for k in self.order]
        if self.any.get():
            names.append("그 밖의 아무 시간" if names else "아무 시간이나")
        txt = ("우선순위: " + " → ".join(names)) if names else "아직 안 골랐어요. 누른 순서대로 먼저 봐요."
        if extra:
            txt += f"  (목록 밖: {', '.join(self.fmt(k) for k in extra)})"
        self.summary.configure(text=txt)


def _md_date(m, d, today):
    """월·일 → 날짜. 한 달보다 더 지난 날이면 내년으로 본다 (12월에 1/3을 적으면 내년 1/3)."""
    for y in (today.year, today.year + 1):
        try:
            x = datetime.date(y, m, d)
        except ValueError:
            continue
        if x >= today - datetime.timedelta(days=31):
            return x
    raise ValueError


def parse_avail(text, today=None):
    """'12/18~12/25' 또는 '12/18~12/20, 12/24' → 날짜 목록(순서대로, 겹침 없음). 비었거나 틀리면 ValueError."""
    today = today or datetime.date.today()

    def one(s):
        s = s.strip().replace(".", "/").replace("월", "/").replace("일", "").replace(" ", "")
        p = [x for x in s.split("/") if x]
        if len(p) != 2 or not all(x.isdigit() for x in p):
            raise ValueError
        return _md_date(int(p[0]), int(p[1]), today)
    out = []
    for part in text.replace("，", ",").replace("～", "~").split(","):
        part = part.strip()
        if not part:
            continue
        if "~" in part:
            a, b = part.split("~", 1)
            a, b = one(a), one(b)
            if b < a or (b - a).days > 92:
                raise ValueError
            out += [a + datetime.timedelta(days=i) for i in range((b - a).days + 1)]
        else:
            out.append(one(part))
    out = sorted(set(out))
    if not out:
        raise ValueError
    return out


def fmt_avail(dates):
    """날짜 목록 → '12/18~12/25' (이어진 날은 ~로 묶음, 떨어진 날은 쉼표)."""
    dates = sorted(set(dates))
    parts, i = [], 0
    while i < len(dates):
        j = i
        while j + 1 < len(dates) and (dates[j + 1] - dates[j]).days == 1:
            j += 1
        a, b = dates[i], dates[j]
        parts.append(f"{a.month}/{a.day}" + (f"~{b.month}/{b.day}" if j > i else ""))
        i = j + 1
    return ", ".join(parts)


def date_picker(master, var, days=28, today=None, avail=None, fallback=None):
    """오늘부터 days일을 7칸씩. 누른 순서 = 우선순위.
    avail(날짜 목록)을 주면 그 날짜들(예약 가능한 날)만 보여 주고, 그 밖에 저장돼 있던 날짜는 버린다
    (다 버려지면 fallback, 없으면 avail 첫날을 고름)."""
    today = today or datetime.date.today()
    items = []
    seq = list(avail) if avail else [today + datetime.timedelta(days=i) for i in range(days)]
    for d in seq:
        items.append(((d.month, d.day), f"{d.month}/{d.day}({WEEK[d.weekday()]})"))

    def parse(s):
        s = s.replace(".", "/").replace("-", "/").replace("월", "/").replace("일", "").replace(" ", "")
        p = [x for x in s.split("/") if x]
        try:
            if len(p) == 2:
                return int(p[0]), int(p[1])
            if len(p) == 1:          # 날짜만 적혀 있으면 가까운 그날
                d = int(p[0])
                return next(k for k, _ in items if k[1] == d)
        except (ValueError, StopIteration):
            return None
        return None
    if avail:
        fb = fallback if fallback in [k for k, _ in items] else items[0][0]
        return OrderPicker(master, var, items, 7, parse, lambda k: f"{k[0]}/{k[1]}", width=9,
                           only_items=True, fallback=fb)
    return OrderPicker(master, var, items, 7, parse, lambda k: f"{k[0]}/{k[1]}", width=9)


def time_picker(master, var, start=(10, 30), end=(21, 0), select_all=False, any_time=True):
    """10:30~21:00, 30분 간격 (이 업체 회차). '아무 시간이나' 체크 = 고른 시간 다음에 아무 시간."""
    items = []
    for h in range(start[0], end[0] + 1):
        for m in (0, 30):
            if start <= (h, m) <= end:
                items.append(((h, m), f"{h}:{m:02d}"))

    def parse(s):
        s = s.strip()
        try:
            if s.startswith(("오전", "오후")):
                pm = s.startswith("오후")
                h, m = (int(x) for x in s[2:].strip().split(":"))
                if pm and h < 12:
                    h += 12
                return h, m
            h, m = (int(x) for x in s.split(":"))
            return h, m
        except ValueError:
            return None
    return OrderPicker(master, var, items, 8, parse, lambda k: f"{k[0]}:{k[1]:02d}",
                       any_word="그 밖의 아무 시간이나" if any_time else None, width=6, select_all=select_all)
