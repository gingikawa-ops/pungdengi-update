"""풍뎅이 — 팝콘D플레이 / 네이버 예약 / CGV / 메가박스 / 크롬 녹화기를 한 프로그램에서.

exe --run-cgv <폴더>  : (내부용) CGV 자동예매를 하위 프로세스로 실행
"""
import ctypes
import os
import sys
import tkinter as tk
from pathlib import Path
from tkinter import messagebox, ttk

# exe로 실행해도 사용자 PC에 설치된 Playwright 브라우저를 쓰도록
os.environ.setdefault("PLAYWRIGHT_BROWSERS_PATH", str(Path(os.environ["LOCALAPPDATA"]) / "ms-playwright"))
if not getattr(sys, "frozen", False):
    sys.path.insert(0, str(Path(__file__).resolve().parent))

# 배포용: 다른 코드를 읽기 전에 새 버전부터 받는다 (self_update.py). 받았으면 새 app_main으로 다시 시작.
if sys.argv[1:2] != ["--run-cgv"] and not os.environ.get("PUNGDENGI_UPDATED"):
    os.environ["PUNGDENGI_UPDATED"] = "1"       # CGV 하위 프로세스도 다시 확인하지 않게
    try:
        import self_update
        _updated = self_update.run()
    except Exception:
        _updated = False
    if _updated:
        import runpy
        runpy.run_path(__file__, run_name=__name__)
        sys.exit()

import ui_common as U  # noqa: E402

TABS = [  # (키, 아이콘, 이름, 설명)
    ("popcon", "🍿", "팝콘D플레이", "취소표 감시"),
    ("naver", "📅", "네이버 예약", "오픈런 새로고침"),
    ("cgv", "🎬", "CGV", "자동 예매"),
    ("mega", "🎞", "메가박스", "자동 감시"),
    ("rec", "⏺", "크롬 녹화기", "작업을 코드로"),
]


class SideItem(tk.Frame):
    """왼쪽 메뉴 한 줄. 고른 메뉴는 둥근 바탕 + 왼쪽 분홍 표시."""

    def __init__(self, master, icon, title, sub, command):
        super().__init__(master, background=U.SIDEBAR, cursor="hand2")
        self.command = command
        self.active = self.hover = False
        self.r = U.px(10)
        self.cv = tk.Canvas(self, background=U.SIDEBAR, highlightthickness=0, bd=0, cursor="hand2")
        self.cv.place(x=0, y=0, relwidth=1, relheight=1)
        self.cv.bind("<Configure>", lambda e: self.paint())
        self.body = tk.Frame(self, background=U.SIDEBAR)
        self.body.pack(fill="x", padx=(U.px(14), U.round_inset(self.r)), pady=U.px(7))
        self.ic = tk.Label(self.body, text=icon, width=2, background=U.SIDEBAR, foreground=U.SIDE_TXT,
                           font=("Segoe UI Emoji", 13))
        self.ic.pack(side="left", padx=(0, U.px(8)))
        self.box = tk.Frame(self.body, background=U.SIDEBAR)
        self.box.pack(side="left", fill="x")
        self.t = tk.Label(self.box, text=title, background=U.SIDEBAR, foreground=U.SIDE_TITLE,
                          font=U.font(11, "semibold"), anchor="w")
        self.t.pack(anchor="w")
        self.s = tk.Label(self.box, text=sub, background=U.SIDEBAR, foreground=U.SIDE_TXT, font=U.font(8), anchor="w")
        self.s.pack(anchor="w")
        for w in (self, self.cv, self.body, self.ic, self.box, self.t, self.s):
            w.bind("<Button-1>", lambda e: self.command())
            w.bind("<Enter>", lambda e: self.set_hover(True))
            w.bind("<Leave>", lambda e: self.after(20, self.check_hover))

    def check_hover(self):
        """안쪽 글자로 옮겨 갈 때도 Leave가 와서, 마우스가 정말 밖으로 나갔는지 본다."""
        x, y = self.winfo_pointerxy()
        rx, ry = self.winfo_rootx(), self.winfo_rooty()
        self.set_hover(rx <= x < rx + self.winfo_width() and ry <= y < ry + self.winfo_height())

    def set_hover(self, on):
        if on != self.hover:
            self.hover = on
            self.paint()

    def paint(self):
        bg = U.SIDE_ACTIVE if self.active else (U.SIDE_HOVER if self.hover else U.SIDEBAR)
        w, h = self.cv.winfo_width(), self.cv.winfo_height()
        self.cv.delete("mark")
        if bg == U.SIDEBAR:
            self.cv.delete("rr")
        else:
            U.round_rect(self.cv, 0, 0, w, h, self.r, bg, U.SIDEBAR)
        if self.active and h > 1:
            bar = U.px(18)
            U.round_rect(self.cv, U.px(5), (h - bar) // 2, U.px(3), bar, U.px(3) // 2, U.BLUSH, bg, tag="mark")
        for w in (self.body, self.ic, self.box, self.t, self.s):
            w.configure(background=bg)
        self.ic.configure(foreground=U.BLUSH if self.active else U.SIDE_TXT)
        self.t.configure(foreground="#FFFFFF" if self.active else U.SIDE_TITLE)

    def set_active(self, on):
        self.active = on
        self.paint()


def brand(side):
    """메뉴 맨 위 이름표: 캐러멜색 둥근 타일 + 풍뎅이."""
    box = tk.Frame(side, background=U.SIDEBAR)
    box.pack(fill="x", padx=U.px(22), pady=(U.px(26), U.px(24)))
    size = U.px(38)
    tile = tk.Canvas(box, width=size, height=size, background=U.SIDEBAR, highlightthickness=0, bd=0)
    tile.pack(side="left")
    U.round_rect(tile, 0, 0, size, size, U.px(11), U.MANE, U.SIDEBAR)
    tile.create_text(size // 2, size // 2, text="풍", fill="#FFFFFF", font=U.font(15, "semibold"))
    words = tk.Frame(box, background=U.SIDEBAR)
    words.pack(side="left", padx=(U.px(12), 0))
    tk.Label(words, text="풍뎅이", background=U.SIDEBAR, foreground=U.SIDE_TITLE,
             font=U.font(16, "semibold")).pack(anchor="w")
    tk.Label(words, text="취소표 · 오픈런 · 녹화", background=U.SIDEBAR, foreground=U.SIDE_TXT,
             font=U.font(8)).pack(anchor="w")


class MainApp:
    def __init__(self, root):
        self.root = root
        self.settings = U.load_settings()
        U.setup_style(root)
        root.title("풍뎅이")
        sw, sh = root.winfo_screenwidth(), root.winfo_screenheight()
        w, h = min(1280, sw - 80), min(860, sh - 100)
        root.geometry(f"{w}x{h}+{(sw - w) // 2}+{max(20, (sh - h) // 2 - 20)}")
        root.minsize(1060, 700)
        root.configure(background=U.BG)

        side = tk.Frame(root, background=U.SIDEBAR, width=U.px(240))
        side.pack(side="left", fill="y")
        side.pack_propagate(False)
        brand(side)
        tk.Label(side, text="메뉴", background=U.SIDEBAR, foreground=U.SIDE_DIM,
                 font=U.font(8, "medium")).pack(anchor="w", padx=U.px(26), pady=(0, U.px(6)))
        self.items = {}
        for key, icon, title, sub in TABS:
            it = SideItem(side, icon, title, sub, lambda k=key: self.show_tab(k))
            it.pack(fill="x", padx=U.px(12), pady=1)
            self.items[key] = it
        SideItem(side, "🔔", "알림 설정", "텔레그램 · 디스코드", self.telegram).pack(
            side="bottom", fill="x", padx=U.px(12), pady=(0, U.px(14)))
        tk.Label(side, text="돈이 드는 결제는 직접 눌러요. (교환권 0원 결제는 설정한 때만 자동) "
                            "팝콘·네이버·CGV·메가박스는 텔레그램·디스코드로 알려요.",
                 background=U.SIDEBAR, foreground=U.SIDE_DIM, font=U.font(8), justify="left",
                 wraplength=U.px(188)).pack(side="bottom", anchor="w", padx=U.px(26), pady=(0, U.px(12)))
        tk.Frame(side, background=U.SIDE_LINE, height=1).pack(side="bottom", fill="x", padx=U.px(22),
                                                               pady=(0, U.px(14)))

        self.content = ttk.Frame(root, style="Bg.TFrame", padding=(28, 24))
        self.content.pack(side="left", fill="both", expand=True)
        self.pages = {}
        self.current = None
        root.protocol("WM_DELETE_WINDOW", self.close)
        self.show_tab(self.settings.get("last_tab", "popcon"))
        root.after(600, self.first_run)
        root.after(self.AUTOSAVE_MS, self.autosave)

    def telegram(self, first_run=False):
        from telegram_setup import TelegramDialog
        TelegramDialog(self.root, first_run)

    def first_run(self):
        """텔레그램·디스코드가 둘 다 아직 연결되지 않았으면 처음 한 번만 설정 창을 띄운다 (배포용을 받은 사람)."""
        import telegram_setup
        if telegram_setup.is_set() or self.settings.get("tg_asked"):
            return
        self.settings["tg_asked"] = True
        self.save()
        self.telegram(first_run=True)

    def save(self, force=False):
        """설정 파일에 쓴다. 바뀐 게 없으면 쓰지 않는다 (자동 저장이 2초마다 불러도 파일을 계속 건드리지 않게).
        비밀번호 암호문(_pw_enc)은 저장할 때마다 글자가 달라지므로 비교에서 뺀다."""
        import json
        snap = json.dumps({k: v for k, v in self.settings.items() if not k.endswith("_pw_enc")},
                          ensure_ascii=False, sort_keys=True, default=str)
        if not force and snap == getattr(self, "_saved_snap", None):
            return
        self._saved_snap = snap
        U.save_settings(self.settings)

    AUTOSAVE_MS = 2000

    def collect(self):
        """열어 본 탭마다 화면에 적힌 값을 설정에 모은다 (각 탭의 저장 함수 그대로)."""
        for page in list(self.pages.values()):
            fn = getattr(page, "save", None) or getattr(page, "save_form", None)
            if fn is None:
                continue
            try:
                fn()
            except Exception:
                pass        # 입력 중인 값이 아직 형식에 안 맞는 등: 다음 차례에 다시

    def autosave(self):
        """설정값 자동 저장: 2초마다 화면 값을 모아, 바뀌었으면 저장한다. 껐다 켜도 그대로 남는다."""
        self.collect()
        self.root.after(self.AUTOSAVE_MS, self.autosave)

    def make(self, key):
        if key == "popcon":
            from tab_popcon import PopconTab as C
        elif key == "naver":
            from tab_naver import NaverTab as C
        elif key == "cgv":
            from tab_cgv import CgvTab as C
        elif key == "mega":
            from tab_mega import MegaTab as C
        else:
            from tab_rec import RecTab as C
        return C(self.content, self)

    def show_tab(self, key):
        if key not in self.items:
            key = "popcon"
        if key not in self.pages:
            try:
                self.pages[key] = self.make(key)
            except Exception as e:
                import traceback
                traceback.print_exc()
                messagebox.showerror("풍뎅이", f"화면을 만들지 못했어요: {e}")
                return
        if self.current:
            self.pages[self.current].pack_forget()
        self.pages[key].pack(fill="both", expand=True)
        for k, it in self.items.items():
            it.set_active(k == key)
        self.current = key
        self.settings["last_tab"] = key
        self.save()

    def close(self):
        self.collect()          # 끄기 직전에 화면에 적힌 값도 저장
        for p in self.pages.values():
            try:
                p.shutdown()
            except Exception:
                pass
        self.save(force=True)
        self.root.destroy()
        os._exit(0)


def main():
    if len(sys.argv) >= 3 and sys.argv[1] == "--run-cgv":
        from tab_cgv import run_cgv_child
        run_cgv_child(sys.argv[2])
        return
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)  # 고해상도 화면에서 흐리지 않게
    except Exception:
        pass
    ctypes.windll.kernel32.CreateMutexW(None, False, "YemaeDoumiSingleton")
    if ctypes.windll.kernel32.GetLastError() == 183:
        ctypes.windll.user32.MessageBoxW(0, "풍뎅이가 이미 실행 중이에요.", "풍뎅이", 0x30)
        return
    root = tk.Tk()

    def on_error(*exc):         # 버튼을 눌렀는데 오류가 나면 조용히 넘어가지 않고 알려 준다
        import datetime
        import traceback
        text = "".join(traceback.format_exception(*exc))
        try:
            with open(U.APP_DIR / "오류기록.log", "a", encoding="utf-8") as f:
                f.write(f"[{datetime.datetime.now():%Y-%m-%d %H:%M:%S}]\n{text}\n")
        except OSError:
            pass
        messagebox.showerror("풍뎅이", f"오류가 났어요: {exc[1]}\n\n오류기록.log에 저장했어요.")
    root.report_callback_exception = on_error
    MainApp(root)
    root.mainloop()


if __name__ == "__main__":
    main()
