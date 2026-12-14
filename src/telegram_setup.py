"""알림 설정 창 (텔레그램·디스코드). 텔레그램 봇 토큰·채팅 ID와 디스코드 웹훅 주소를 받아
소스코드\\secret_config.py에 저장한다. 둘 중 하나만 넣어도 되고, 둘 다 넣으면 둘 다로 알림이 간다.

배포용 exe를 받은 사람이 처음 켤 때, 또는 왼쪽 아래 [알림 설정]을 누를 때 열린다.
"""
import json
import tkinter as tk
import urllib.parse
import urllib.request
import webbrowser
from pathlib import Path
from tkinter import messagebox, ttk

import tg_send
import ui_common as U

SECRET = Path(__file__).resolve().parent / "secret_config.py"


def _read():
    ns = {}
    try:
        exec(SECRET.read_text(encoding="utf-8"), ns)
    except Exception:
        pass
    return ns


def current():
    """지금 저장된 텔레그램 (토큰, 채팅 ID). 없으면 빈 값."""
    ns = _read()
    return str(ns.get("BOT_TOKEN", "") or ""), str(ns.get("CHAT_ID", "") or "")


def current_discord():
    """지금 저장된 디스코드 웹훅 주소. 없으면 빈 값."""
    return str(_read().get("DISCORD_WEBHOOK", "") or "")


def is_set():
    """텔레그램이나 디스코드 중 하나라도 연결돼 있으면 True."""
    tok, chat = current()
    return bool(tok and chat) or bool(current_discord())


def current_name():
    """알림 앞에 붙일 이름 (배포판만 씀). 없으면 빈 값."""
    return str(_read().get("SENDER_NAME", "") or "")


def save(token, chat, hook=None, name=None):
    """저장. hook·name을 안 주면 그 설정은 그대로 둔다."""
    if hook is None:
        hook = current_discord()
    if name is None:
        name = current_name()
    SECRET.write_text("# 알림 설정 (풍뎅이 왼쪽 아래 [알림 설정]에서 바꿀 수 있어요)\n"
                      "# 이 파일은 다른 사람에게 주거나 인터넷에 올리지 마세요.\n"
                      f"BOT_TOKEN = {token!r}\nCHAT_ID = {chat!r}\n"
                      f"DISCORD_WEBHOOK = {hook!r}\n"
                      f"SENDER_NAME = {name!r}   # 알림 앞에 [이름]으로 붙음 (비우면 가원 님 PC는 가원, 배포판은 컴퓨터 이름)\n",
                      encoding="utf-8")


def api(token, method, **params):
    url = f"https://api.telegram.org/bot{token}/{method}"
    data = urllib.parse.urlencode(params).encode() if params else None
    with urllib.request.urlopen(url, data=data, timeout=10) as r:
        return json.loads(r.read())


def find_chat_id(token):
    """봇에게 최근 보낸 메시지에서 채팅 ID를 찾는다."""
    res = api(token, "getUpdates").get("result", [])
    for u in reversed(res):
        msg = u.get("message") or u.get("channel_post") or u.get("my_chat_member") or {}
        chat = msg.get("chat") or {}
        if "id" in chat:
            return str(chat["id"])
    return ""


class TelegramDialog(tk.Toplevel):
    def __init__(self, master, first_run=False):
        super().__init__(master)
        self.title("알림 설정 (텔레그램·디스코드)")
        self.configure(background=U.BG)
        self.resizable(False, False)
        self.transient(master)
        tok, chat = current()
        self.token = tk.StringVar(value=tok)
        self.chat = tk.StringVar(value=chat)
        self.hook = tk.StringVar(value=current_discord())
        self.name = tk.StringVar(value=current_name())

        box = ttk.Frame(self, style="Bg.TFrame", padding=24)
        box.pack(fill="both", expand=True)
        head = ("처음 오셨네요! 알림 받을 텔레그램이나 디스코드를 연결해 주세요." if first_run
                else "알림 받을 곳 (텔레그램·디스코드)")
        ttk.Label(box, text=head, font=(U.FONT, 13, "bold"), background=U.BG).pack(anchor="w")
        ttk.Label(box, text="취소표를 찾거나 예매하면 알려 줘요. 둘 중 하나만 연결해도 되고, 안 써도 프로그램은 쓸 수 있어요.",
                  background=U.BG, foreground=U.SUB).pack(anchor="w", pady=(6, 0))
        # 누구 알림인지 구분되게 모든 알림 앞에 [이름]을 붙인다
        n = ttk.Frame(box, style="Bg.TFrame")
        n.pack(fill="x", pady=(12, 0))
        ttk.Label(n, text="내 이름", background=U.BG).pack(side="left")
        ttk.Entry(n, textvariable=self.name, width=16).pack(side="left", padx=(10, 8))
        ttk.Label(n, text="알림 앞에 [이름]으로 붙어요. 비우면 " + ("컴퓨터 이름" if tg_send.is_share() else "[가원]"),
                  background=U.BG, foreground=U.SUB).pack(side="left")

        # ---- 디스코드 (웹훅 주소 하나만 붙여 넣으면 끝) ----
        ttk.Label(box, text="디스코드", font=(U.FONT, 11, "bold"), background=U.BG).pack(anchor="w", pady=(16, 0))
        dguide = ("1. 디스코드에서 알림 받을 서버의 채널 옆 톱니(채널 편집) > 연동 > 웹후크 > 새 웹후크를 눌러요.\n"
                  "2. [웹후크 URL 복사]를 누르고 아래 칸에 붙여 넣은 뒤, [디스코드 테스트]로 확인하고 [저장]해요.")
        ttk.Label(box, text=dguide, background=U.BG, foreground=U.SUB, justify="left").pack(anchor="w", pady=(4, 8))
        d = ttk.Frame(box, style="Bg.TFrame")
        d.pack(fill="x")
        ttk.Label(d, text="웹후크 URL", background=U.BG).grid(row=0, column=0, sticky="w", pady=4)
        ttk.Entry(d, textvariable=self.hook, width=52).grid(row=0, column=1, sticky="we", padx=(10, 0))
        ttk.Button(d, text="디스코드 테스트", command=self.test_discord).grid(row=1, column=1, sticky="e", pady=(4, 0))

        # ---- 텔레그램 ----
        ttk.Label(box, text="텔레그램", font=(U.FONT, 11, "bold"), background=U.BG).pack(anchor="w", pady=(16, 0))
        guide = ("1. 텔레그램에서 @BotFather 를 찾아 /newbot 을 보내고, 봇 이름을 정해요.\n"
                 "2. BotFather가 준 토큰(숫자:영문 섞인 긴 글자)을 아래 [봇 토큰]에 붙여 넣어요.\n"
                 "3. 방금 만든 봇과 대화를 열어 아무 메시지(예: 안녕)나 보내요.\n"
                 "4. [채팅 ID 찾기]를 누르고, [텔레그램 테스트]로 알림이 오는지 확인한 뒤 [저장]해요.")
        ttk.Label(box, text=guide, background=U.BG, foreground=U.SUB, justify="left").pack(anchor="w", pady=(4, 8))

        g = ttk.Frame(box, style="Bg.TFrame")
        g.pack(fill="x")
        ttk.Label(g, text="봇 토큰", background=U.BG).grid(row=0, column=0, sticky="w", pady=4)
        ttk.Entry(g, textvariable=self.token, width=52).grid(row=0, column=1, columnspan=2, sticky="we", padx=(10, 0))
        ttk.Label(g, text="채팅 ID", background=U.BG).grid(row=1, column=0, sticky="w", pady=4)
        ttk.Entry(g, textvariable=self.chat, width=24).grid(row=1, column=1, sticky="w", padx=(10, 0))
        ttk.Button(g, text="채팅 ID 찾기", command=self.find).grid(row=1, column=2, sticky="e")

        self.msg = ttk.Label(box, text="", background=U.BG, foreground=U.SUB, wraplength=600, justify="left")
        self.msg.pack(anchor="w", pady=(10, 0))

        row = ttk.Frame(box, style="Bg.TFrame")
        row.pack(fill="x", pady=(14, 0))
        ttk.Button(row, text="BotFather 열기", command=lambda: webbrowser.open("https://t.me/BotFather")).pack(side="left")
        ttk.Button(row, text="텔레그램 테스트", command=self.test).pack(side="left", padx=6)
        ttk.Button(row, text="저장", style="Accent.TButton", command=self.ok).pack(side="right")
        ttk.Button(row, text="나중에" if first_run else "닫기", command=self.destroy).pack(side="right", padx=6)

        self.update_idletasks()
        x = master.winfo_rootx() + (master.winfo_width() - self.winfo_width()) // 2
        y = master.winfo_rooty() + (master.winfo_height() - self.winfo_height()) // 3
        self.geometry(f"+{max(0, x)}+{max(0, y)}")
        self.grab_set()

    def say(self, text, kind="sub"):
        self.msg.configure(text=text, foreground={"ok": U.OK, "err": U.ERR}.get(kind, U.SUB))
        self.update_idletasks()

    def find(self):
        tok = self.token.get().strip()
        if not tok:
            return self.say("봇 토큰을 먼저 넣어 주세요.", "err")
        self.say("찾는 중…")
        try:
            chat = find_chat_id(tok)
        except Exception as e:
            return self.say(f"토큰을 확인해 주세요. ({e.__class__.__name__})", "err")
        if not chat:
            return self.say("못 찾았어요. 봇과 대화를 열어 메시지를 하나 보낸 뒤 다시 눌러 주세요.", "err")
        self.chat.set(chat)
        self.say("채팅 ID를 찾았어요. [텔레그램 테스트]로 확인해 보세요.", "ok")

    def test(self):
        tok, chat = self.token.get().strip(), self.chat.get().strip()
        if not tok or not chat:
            return self.say("봇 토큰과 채팅 ID를 둘 다 넣어 주세요.", "err")
        try:
            ok = api(tok, "sendMessage", chat_id=chat, text=tg_send.tag() + "풍뎅이 알림 테스트예요").get("ok")
        except Exception as e:
            ok, err = False, e.__class__.__name__
        else:
            err = "응답 실패"
        self.say("텔레그램을 확인해 보세요. 메시지가 왔으면 [저장]을 누르세요." if ok
                 else f"보내지 못했어요 ({err}). 토큰과 채팅 ID를 확인해 주세요.", "ok" if ok else "err")

    def check_hook(self):
        hook = self.hook.get().strip()
        if hook and not tg_send.DISCORD_RE.match(hook):
            self.say("디스코드 웹후크 URL이 아니에요. https://discord.com/api/webhooks/ 로 시작하는 주소를 붙여 넣어 주세요.", "err")
            return None
        return hook

    def test_discord(self):
        hook = self.check_hook()
        if hook is None:
            return
        if not hook:
            return self.say("디스코드 웹후크 URL을 먼저 넣어 주세요.", "err")
        self.say("보내는 중…")
        ok, err = tg_send.discord_post(hook, tg_send.tag() + "풍뎅이 알림 테스트예요", tries=1)
        self.say("디스코드 채널을 확인해 보세요. 메시지가 왔으면 [저장]을 누르세요." if ok
                 else f"보내지 못했어요 ({err[:60]}). 웹후크 URL을 확인해 주세요.", "ok" if ok else "err")

    def ok(self):
        tok, chat = self.token.get().strip(), self.chat.get().strip()
        if bool(tok) != bool(chat):
            return self.say("봇 토큰과 채팅 ID를 둘 다 넣거나, 둘 다 비워 주세요.", "err")
        hook = self.check_hook()
        if hook is None:
            return
        save(tok, chat, hook, self.name.get().strip())
        on = "·".join(n for n, v in (("텔레그램", tok), ("디스코드", hook)) if v)
        messagebox.showinfo("풍뎅이", f"저장했어요 ({on}). 풍뎅이를 껐다 켜면 적용돼요." if on
                            else "알림을 껐어요. 풍뎅이를 껐다 켜면 적용돼요.", parent=self)
        self.destroy()
