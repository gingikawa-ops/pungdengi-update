"""감시 목록 항목의 상세 정보: 실제로 어떻게 감시·예매하는지 글로 풀어 보여 준다. (CGV·메가박스 공용)"""
import datetime
import tkinter as tk
from tkinter import ttk

import cgv_gui
import ui_common as U


def to_min(hhmm):
    return int(hhmm[:2]) * 60 + int(hhmm[2:])


def clock(m):
    return f"{m // 60:02d}:{m % 60:02d}"


END = to_min("2959")


def span(a, b):
    return ("첫 회차" if a == 0 else clock(a)) + " ~ " + ("마지막 회차" if b >= END else clock(b))


def raw_tiers(f):
    out = []
    for lo, hi in f["tiers"]:
        lo, hi = cgv_gui.parse_hhmm(lo), cgv_gui.parse_hhmm(hi)
        if lo or hi:
            out.append((lo or "0000", hi or "2959"))
    return out


def tier_lines(f, warns):
    """순위마다 '적은 시간'과 (앞 순위와 겹치면) '실제로 쓰이는 시간'."""
    try:
        tiers = cgv_gui.only_after(raw_tiers(f), f)
    except ValueError as e:
        return [("시간", f"확인 필요: {e}")]
    rows, used = [], set()
    for i, (lo, hi) in enumerate(tiers, 1):
        name = f"{i}순위" if len(tiers) > 1 else "시간대"
        a, b = to_min(lo), to_min(hi)
        if a > b:
            rows.append((name, f"{clock(a)} ~ {clock(b)}"))
            warns.append(f"{name}는 시작({clock(a)})이 끝({clock(b)})보다 늦어서 잡히는 회차가 없어요.")
            continue
        left = [m for m in range(a, b + 1) if m not in used]
        parts = []
        for m in left:
            if parts and parts[-1][1] == m - 1:
                parts[-1][1] = m
            else:
                parts.append([m, m])
        text = span(a, b)
        if not left:
            text += "  (앞 순위와 겹쳐서 쓰이지 않아요)"
        elif len(left) < b - a + 1:
            text += "  → 앞 순위와 겹치는 시간을 빼면 " + ", ".join(span(x, y) for x, y in parts)
        rows.append((name, text))
        used.update(left)
    if not rows:
        rows.append(("시간", "적은 시간대가 없어요."))
    return rows


def date_rows(f, warns):
    today = datetime.date.today().strftime("%Y%m%d")
    old = [d for d in f["dates"] if d < today]
    if old:
        warns.append("지난 날짜는 감시하지 않아요: " + ", ".join(cgv_gui.fmt_date(d) for d in old))
    return [("날짜", ", ".join(f"{cgv_gui.fmt_date(d)} ({d[:4]}년)" for d in sorted(f["dates"])) or "없음")]


def movie_rows(f, titles, warns):
    kw = f["movie_keyword"].strip()
    rows = [("영화", f"제목에 '{kw}'이(가) 들어간 영화")]
    hit = sorted({t for t in titles if kw and kw in t})
    if hit:
        rows.append(("걸리는 영화", ", ".join(hit) + "  (마지막 [불러오기] 기준)"))
    if len(hit) > 1:
        warns.append(f"'{kw}'에 걸리는 영화가 {len(hit)}편이에요. 모두 예매 대상이에요: {', '.join(hit)}")
    return rows


def seat_order(rows, block, center, center_first, n):
    """다 비어 있을 때 고르는 순서 (감시 프로그램의 점수 계산과 같다)."""
    center, (lo, hi) = set(center), block
    mid = sum(center) / len(center)
    out = []
    for r, row in enumerate(rows):
        for s in range(lo, hi - n + 2):
            nos = set(range(s, s + n))
            c = 0 if nos <= center or center <= nos else 1
            dist = abs(sum(nos) / n - mid)
            out.append(((c, r, dist) if center_first else (r, c, dist), f"{row}{s}" + (f"-{s + n - 1}" if n > 1 else "")))
    return [name for _, name in sorted(out, key=lambda x: x[0])]


def seat_rows(f, rows, block, center, warns, learned=None, auto_rows=False):
    """rows·block·center: 화면에 적은 글자."""
    out = [("연석 수", f"{f['seats_n']}연석 (나란히 붙은 자리만, 성인 {f['seats_n']}명)")]
    rows = "".join(ch for ch in rows.upper() if ch.isalpha())
    if not rows and auto_rows:
        return out + [("좌석", "자동 (좌석 배치를 보고 가운데를 골라요)")]
    out.append(("열 순서", " > ".join(rows) + "  (여기 없는 열은 예매하지 않아요)" if rows else "없음"))
    try:
        n = int(f["seats_n"])
        blk = block.replace("~", "-").replace(" ", "")
        b = tuple(sorted(int(x) for x in blk.split("-"))) if blk else None
        c = [int(x) for x in center.replace(" ", "").split(",") if x]
        if b and len(b) != 2:
            raise ValueError
    except ValueError:
        return out + [("좌석 번호", f"확인 필요: 허용 {block or '없음'} / 정중앙 {center or '없음'}")]
    if b and not c:
        m = (b[0] + b[1]) / 2
        c = sorted({int(m), int(m + 0.5)})
    out.append(("허용 좌석", f"{b[0]} ~ {b[1]}번만" if b else "가운데 블럭 자동"))
    out.append(("정중앙", ", ".join(map(str, c)) + "번"))
    out.append(("우선 기준", "정중앙이 먼저, 그다음 열 순서" if f["center_first"] else "열 순서가 먼저, 그다음 정중앙"))
    if b:
        if b[1] - b[0] + 1 < n:
            warns.append(f"허용 좌석 {b[0]}~{b[1]}번 안에는 {n}연석이 들어갈 수 없어요.")
        if not all(b[0] <= x <= b[1] for x in c):
            warns.append(f"정중앙 {', '.join(map(str, c))}번이 허용 좌석 {b[0]}~{b[1]}번 밖에 있어요.")
        order = seat_order(rows, b, c, f["center_first"], n) if rows and c else []
        if order:
            out.append(("고르는 순서", " → ".join(order[:6]) + (" → …" if len(order) > 6 else "")
                        + "\n(모두 비어 있다고 할 때. 팔린 자리는 건너뛰어요)"))
    if learned:
        lb, lc = learned["block"], learned["center"]
        out.append(("이 관 추천값", f"열 {learned['rows']} / {lb[0]}-{lb[1]}번 / 정중앙 {','.join(map(str, lc))}"))
        if b and (b[0] < lb[0] or b[1] > lb[1]):
            warns.append(f"허용 좌석 {b[0]}-{b[1]}번이 이 관의 가운데 블럭 {lb[0]}-{lb[1]}번을 벗어나요. 옆 블럭 자리도 잡을 수 있어요.")
        if b and set(c) != set(lc):
            warns.append(f"정중앙을 {','.join(map(str, c))}번으로 적었는데, 이 관의 추천 정중앙은 {','.join(map(str, lc))}번이에요.")
    return out


def after_rows(f):
    return [("이후만 예매", f"켜짐: {f['after_time']} 정각부터 (그 전 회차는 예매하지 않아요)" if f.get("after_on") else "꺼짐")]


def night_rows(f):
    try:
        n = cgv_gui.night_skip(f)
    except ValueError as e:
        return [("새벽 회차 빼기", f"확인 필요: {e}")]
    if not n:
        return [("새벽 회차 빼기", "꺼짐 (새벽 회차도 예매해요)")]
    return [("새벽 회차 빼기", f"켜짐: {n[0][:2]}:{n[0][2:]} ~ {n[1][:2]}:{n[1][2:]} 전에 시작하는 회차는 예매하지 않아요 "
                         "(CGV의 24:xx·25:xx 표기 포함)")]


def show(parent, title, sections, warns, on_edit):
    """sections: [(제목, [(이름, 값), ...]), ...]"""
    w = tk.Toplevel(parent, background=U.CARD)
    w.title("상세 정보")
    w.geometry("680x640")
    w.transient(parent.winfo_toplevel())
    foot = ttk.Frame(w, style="Panel.TFrame", padding=(18, 10))
    foot.pack(side="bottom", fill="x")
    ttk.Button(foot, text="닫기", command=w.destroy).pack(side="right")

    def edit():
        w.destroy()
        on_edit()
    ttk.Button(foot, text="화면으로 불러와서 고치기", command=edit).pack(side="right", padx=8)
    bar = ttk.Scrollbar(w)
    bar.pack(side="right", fill="y")
    t = tk.Text(w, wrap="word", relief="flat", bd=0, background=U.CARD, foreground=U.TEXT, padx=18, pady=14,
                font=(U.FONT, 10), spacing1=3, spacing3=3, tabs=("110",), yscrollcommand=bar.set, cursor="arrow")
    t.pack(side="left", fill="both", expand=True)
    bar.configure(command=t.yview)
    t.tag_configure("title", font=(U.FONT, 13, "bold"), spacing3=8)
    t.tag_configure("head", font=(U.FONT, 10, "bold"), foreground=U.ACCENT, spacing1=12)
    t.tag_configure("warn", foreground=U.ERR, lmargin2=18)
    t.tag_configure("ok", foreground=U.OK)
    t.tag_configure("key", foreground=U.SUB)
    t.tag_configure("row", lmargin2=110)
    t.insert("end", title + "\n", "title")
    if warns:
        t.insert("end", "확인이 필요한 것\n", "head")
        for x in warns:
            t.insert("end", f"⚠ {x}\n", "warn")
    else:
        t.insert("end", "✔ 잘못된 값이 보이지 않아요. 아래 내용이 생각한 것과 같은지 확인하세요.\n", "ok")
    for head, rows in sections:
        t.insert("end", head + "\n", "head")
        for k, v in rows:
            for i, line in enumerate(str(v).split("\n")):
                t.insert("end", (k if i == 0 else "") + "\t", ("key", "row"))
                t.insert("end", line + "\n", "row")
    t.configure(state="disabled")
    w.bind("<Escape>", lambda e: w.destroy())
    w.focus_set()
    w.body = t
    return w
