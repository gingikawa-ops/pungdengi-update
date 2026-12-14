"""크롬 녹화기 탭: 크롬에서 한 작업을 코드·화면 기록으로 남김 (기존 크롬녹화기 엔진 그대로)."""
import queue
import subprocess
import tkinter as tk
from pathlib import Path
from tkinter import messagebox, ttk

import chrome_rec_core as core
import ui_common as U


class RecTab(ttk.Frame):
    def __init__(self, master, app):
        super().__init__(master, style="Bg.TFrame")
        self.app = app
        self.ui = queue.Queue()
        self.eng = None
        self.cur_code = ""
        self.apply_dir()

        U.page_header(self, "크롬 녹화기",
                      "전용 크롬이나 켜져 있는 브라우저에서 하는 클릭·입력·페이지 이동을 코드로 기록해요. 만든 zip을 Claude에게 보내면 자동화를 만들 수 있어요.")
        bar = U.Card(self, pad=12).pack(fill="x")
        row = ttk.Frame(bar, style="Panel.TFrame")
        row.pack(fill="x")
        ttk.Button(row, text="전용 크롬 열기", command=self.open_chrome).pack(side="left")
        self.run_btn = ttk.Button(row, text="켜진 브라우저 연결", command=self.attach_running)
        self.run_btn.pack(side="left", padx=(8, 0))
        self.rec_btn = ttk.Button(row, text="●  녹화 시작", command=self.toggle_rec, style="Accent.TButton",
                                  state="disabled")
        self.rec_btn.pack(side="left", padx=8)
        ttk.Button(row, text="녹화 폴더", command=lambda: U.open_folder(core.OUT_DIR)).pack(side="left")
        self.hl_var = tk.BooleanVar(value=app.settings.get("rec_hl", True))
        U.autosave(self, (self.hl_var,), self.save)
        ttk.Checkbutton(row, text="마우스 아래 빨간 테두리", variable=self.hl_var, command=self.toggle_hl,
                        style="Card.TCheckbutton").pack(side="left", padx=8)
        self.pill = U.StatusPill(row, "[크롬 열기]를 누르세요")
        self.pill.pack(side="right")

        live = U.Card(self, "마우스 아래 (실시간)", "크롬에서 마우스를 올린 요소의 정보와 자동화 코드가 바로 보여요.").pack(
            fill="x", pady=(12, 0))
        well = U.Well(live)
        well.pack(fill="x")
        self.live = tk.Text(well.inner, height=7, font=("Consolas", 10), wrap="word", relief="flat", bd=0,
                            background=U.WELL, foreground=U.TEXT, padx=8, pady=4, highlightthickness=0)
        self.live.pack(fill="x")
        ttk.Button(live, text="코드 복사", command=self.copy_code).pack(anchor="w", pady=(8, 0))

        steps = U.Card(self, "녹화된 동작").pack(fill="both", expand=True, pady=(12, 0))
        self.steps = U.LogBox(steps, height=8)
        self.steps.pack(fill="both", expand=True)
        self.after(100, self.poll)
        if core.cdp_alive():
            self.connect()

    def save(self):
        self.app.settings["rec_hl"] = self.hl_var.get()
        self.app.save()

    def apply_dir(self):
        base = Path(self.app.settings["rec_dir"])
        core.HERE, core.OUT_DIR, core.PROFILE = base, base / "녹화", base / "크롬프로필"

    def open_chrome(self):
        ok, msg = core.open_chrome()
        if not ok:
            messagebox.showwarning("크롬 열기", msg)
            return
        self.connect()

    def attach_running(self):
        """평소 쓰는, 이미 켜진 크롬·엣지·웨일에 연결 (사용자가 원격 디버깅을 허용한 경우에만 가능)."""
        if self.eng is not None and self.eng.thread.is_alive():
            messagebox.showinfo("켜진 브라우저 연결", "이미 연결돼 있어요. 다른 브라우저로 바꾸려면 풍뎅이를 껐다 켜 주세요."
                                if self.eng.rec else "이미 연결돼 있어요.")
            return
        found = core.find_running()
        if not found:
            messagebox.showinfo("켜진 브라우저 연결", core.ATTACH_HELP)
            return
        if len(found) == 1:
            self.connect(found[0])
            return
        m = tk.Menu(self, tearoff=False)
        for f in found:
            m.add_command(label=f[0], command=lambda f=f: self.connect(f))
        m.tk_popup(self.run_btn.winfo_rootx(), self.run_btn.winfo_rooty() + self.run_btn.winfo_height())

    def connect(self, target=None):
        if self.eng is not None and self.eng.thread.is_alive():
            return
        self.eng = core.Engine(self.ui, *(target or ()))
        self.eng.hl = self.hl_var.get()
        self.eng.start()
        self.rec_btn.configure(state="normal", text="●  녹화 시작")
        self.pill.set(f"{target[0]}에 연결하는 중… 브라우저에서 [허용]을 누르세요" if target else "크롬에 연결하는 중…", "run")

    def toggle_rec(self):
        if self.eng is None or not self.eng.thread.is_alive():
            return
        if self.eng.rec:
            self.eng.cmd.put("rec_off")
            self.rec_btn.configure(text="저장하는 중…", state="disabled")
        else:
            self.steps.clear()
            self.eng.cmd.put("rec_on")
            self.rec_btn.configure(text="■  녹화 끝내기")
            self.pill.set("녹화 중", "err")

    def toggle_hl(self):
        if self.eng is not None:
            self.eng.cmd.put("hl_on" if self.hl_var.get() else "hl_off")

    def copy_code(self):
        if self.cur_code:
            self.clipboard_clear()
            self.clipboard_append(self.cur_code)
            self.pill.set("코드를 복사했어요", "ok")

    def poll(self):
        try:
            while True:
                m = self.ui.get_nowait()
                if m[0] == "hover":
                    ev = m[1]
                    el = ev.get("el") or {}
                    self.cur_code = ev.get("code", "")
                    lines = [f"창{ev.get('win')}  {ev.get('frame')}   {core.mask_text(ev.get('url', ''))[:110]}",
                             f"요소    {core.mask_text(core.el_desc(el))}",
                             f"코드    {self.cur_code}",
                             f"선택자  {el.get('sel', '')}",
                             f"HTML    {core.mask_text(el.get('html', ''))}"]
                    self.live.delete("1.0", "end")
                    self.live.insert("1.0", "\n".join(lines))
                elif m[0] == "step":
                    self.steps.add(m[1] + (("\n      " + m[2]) if m[2] else ""))
                elif m[0] == "state":
                    self.pill.set(m[1][:40], "err" if self.eng and self.eng.rec else "ok")
                elif m[0] == "done":
                    z, n, s = m[1], m[2], m[3]
                    self.rec_btn.configure(text="●  녹화 시작", state="normal")
                    self.pill.set(f"저장함: 동작 {n}개 · 화면 {s}개", "ok")
                    if messagebox.askyesno("녹화 끝", f"녹화를 저장했어요. (동작 {n}개 · 화면 {s}개)\n\n{z}\n\n"
                                                    "이 zip 파일을 Claude에게 보내면 돼요.\n폴더를 열까요?"):
                        subprocess.Popen(["explorer", "/select,", z])
                elif m[0] == "stopped":
                    self.rec_btn.configure(state="disabled", text="●  녹화 시작")
                    self.pill.set("연결 끊김 · 다시 연결하세요", "idle")
        except queue.Empty:
            pass
        except Exception as e:
            self.steps.add(f"화면 오류: {e}")
        self.after(60, self.poll)

    def shutdown(self):
        if self.eng is not None and self.eng.thread.is_alive():
            if self.eng.rec:
                self.eng.cmd.put("rec_off")
            self.eng.cmd.put("quit")
            self.eng.thread.join(8)
