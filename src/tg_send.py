"""알림 보내기 (팝콘·메가박스·네이버·CGV 공통): 텔레그램·디스코드로, 실패하면 몇 번 다시 보낸다.

2026-12-03 10:12 팝콘 예매 완료 알림이 'HTTP Error 429: Too Many Requests'로 한 번 거절되고
다시 보내지 않아 알림이 사라졌다. 텔레그램은 429 때 몇 초 뒤에 다시 보내라고(retry_after) 알려 준다.
"""
import json
import time
import urllib.error
import urllib.request

TRIES = 4                   # 처음 1번 + 다시 3번
WAITS = (2, 5, 10)          # 429가 아닌 실패(인터넷 끊김 등) 뒤 기다리는 초
MAX_WAIT = 30               # 429가 아무리 길게 기다리라고 해도 이 이상은 안 기다린다


def post(url, data, headers=None, timeout=10, tries=TRIES):
    """텔레그램 API에 보낸다. 돌려주는 값: (성공 여부, 실패 이유). 실패해도 예외를 내지 않는다."""
    err = ""
    for i in range(tries):
        try:
            req = urllib.request.Request(url, data=data, headers=headers or {})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                if json.loads(r.read().decode("utf-8")).get("ok", False):
                    return True, ""
                err = "응답 ok=false"
                wait = WAITS[min(i, len(WAITS) - 1)]
        except urllib.error.HTTPError as e:
            err = f"HTTPError: {e}"
            wait = WAITS[min(i, len(WAITS) - 1)]
            if e.code == 429:
                try:
                    wait = int(json.loads(e.read().decode("utf-8"))["parameters"]["retry_after"]) + 1
                except Exception:
                    wait = 5
            elif 400 <= e.code < 500:
                return False, err           # 토큰·채팅방이 잘못된 경우 등: 다시 보내도 안 된다
        except Exception as e:
            err = f"{e.__class__.__name__}: {str(e)[:100]}"
            wait = WAITS[min(i, len(WAITS) - 1)]
        if i < tries - 1:
            time.sleep(min(wait, MAX_WAIT))
    if tries > 1:
        err += f" ({tries}번 시도)"
    return False, err


# ---------- 텔레그램·디스코드 함께 보내기 (2026-12-09 디스코드 추가) ----------
# 배포판을 받은 사람이 텔레그램 없이 디스코드 웹훅 주소만 붙여 넣어도 알림을 받을 수 있게 한다.
# 설정은 소스코드\secret_config.py 의 BOT_TOKEN·CHAT_ID(텔레그램), DISCORD_WEBHOOK(디스코드).
# 둘 다 있으면 둘 다, 하나만 있으면 그쪽으로만 보낸다. 바꾼 설정은 풍뎅이를 다시 켜면 적용된다.
import re
import threading
import uuid

DISCORD_RE = re.compile(r"^https://(?:(?:ptb|canary)\.)?discord(?:app)?\.com/api/(?:v\d+/)?webhooks/\d+/[\w-]+/?$")
DISCORD_MAX = 2000          # 디스코드 메시지 글자 수 한도
UA = "DiscordBot (https://github.com/, 1.0) Pungdengi"   # 기본 Python UA는 디스코드(Cloudflare)가 막을 수 있다

_keys = None


def keys():
    """(텔레그램 토큰, 채팅 ID, 디스코드 웹훅). 처음 부를 때 secret_config.py에서 읽는다."""
    global _keys
    if _keys is None:
        try:
            import secret_config as s
            _keys = (str(getattr(s, "BOT_TOKEN", "") or ""), str(getattr(s, "CHAT_ID", "") or ""),
                     str(getattr(s, "DISCORD_WEBHOOK", "") or "").strip())
        except Exception:
            _keys = ("", "", "")
    return _keys


def is_share():
    """배포판(풍뎅이_배포용.exe)으로 켰으면 True. exe가 소스코드를 풀 때 .배포판 표시 파일을 만든다 (exe_main.py)."""
    from pathlib import Path
    return (Path(__file__).resolve().parent / ".배포판").exists()


def sender_name():
    """알림 맨 앞에 붙일 보낸 사람 이름. 설정의 SENDER_NAME, 없으면 가원 님 PC(배포판 아님)는 '가원',
    배포판은 컴퓨터 이름."""
    try:
        import secret_config as s
        name = str(getattr(s, "SENDER_NAME", "") or "").strip()
    except Exception:
        name = ""
    if not name and not is_share():
        name = "가원"
    if not name:
        import platform
        name = platform.node() or "이름 없음"
    return name


def tag():
    """모든 알림 맨 앞에 붙는 보낸 사람 표시 (예: '[가원] ', '[철수] ').
    여러 사람이 한 채널로 받아도 누구 알림인지(발견·잡았다·놓쳤다) 구분되게 (사용자 요청, 2026-12-09)."""
    return f"[{sender_name()}] "


def tg_on():
    tok, chat, _ = keys()
    return bool(tok and chat)


def dc_on():
    return bool(keys()[2])


def any_on():
    return tg_on() or dc_on() or bool(owner_keys())


# ---------- 배포판 → 가원 님 텔레그램 (2026-12-09) ----------
# 배포판을 받은 사람이 잡았는지·놓쳤는지를 가원 님 텔레그램으로도 보낸다 (받는 사람 자기 알림은 그대로).
# 열쇠는 build_exe.py --with-owner-telegram 으로 만든 배포판에만 owner_config.py로 들어간다.
# 발견 알림(취소표·자리 발견, 회차 오픈)과 로그인 풀림 같은 안내는 보내지 않는다. QR 사진도 안 보낸다.
NOT_OWNER_RE = re.compile(r"발견!|회차 오픈|회차가 열려|예매가 열렸어요|로그인이 풀|감시가 멈췄|조회를 막고|예약창이 안 열렸")
_owner = None


def owner_keys():
    """(가원 님 봇 토큰, 채팅 ID). 배포판이 아니거나 열쇠가 없으면 None."""
    global _owner
    if _owner is None:
        _owner = ()
        if is_share():
            try:
                import owner_config as o
                tok, chat = str(o.OWNER_BOT_TOKEN or ""), str(o.OWNER_CHAT_ID or "")
                if tok and chat:
                    _owner = (tok, chat)
            except Exception:
                pass
    return _owner or None


def to_owner(text, png=None):
    """이 알림을 가원 님 텔레그램으로도 보낼지: 배포판의 잡았다·놓쳤다·예매완료·실패 같은 결과 알림만."""
    return png is None and bool(owner_keys()) and not NOT_OWNER_RE.search(text)


def discord_post(webhook, text, png=None, timeout=10, tries=TRIES):
    """디스코드 웹훅으로 보낸다 (png를 주면 사진도). 돌려주는 값: (성공 여부, 실패 이유). 예외를 내지 않는다."""
    if len(text) > DISCORD_MAX:
        text = text[:DISCORD_MAX - 1] + "…"
    payload = json.dumps({"content": text, "allowed_mentions": {"parse": []}}).encode("utf-8")
    if png is None:
        data, ctype = payload, "application/json"
    else:
        b = uuid.uuid4().hex
        data = (f'--{b}\r\nContent-Disposition: form-data; name="payload_json"\r\n'
                f'Content-Type: application/json\r\n\r\n'.encode("utf-8") + payload + b"\r\n"
                + f'--{b}\r\nContent-Disposition: form-data; name="files[0]"; filename="qr.png"\r\n'
                  f'Content-Type: image/png\r\n\r\n'.encode("utf-8") + png + b"\r\n"
                + f"--{b}--\r\n".encode("utf-8"))
        ctype = f"multipart/form-data; boundary={b}"
    headers = {"Content-Type": ctype, "User-Agent": UA}
    err = ""
    for i in range(tries):
        wait = WAITS[min(i, len(WAITS) - 1)]
        try:
            req = urllib.request.Request(webhook, data=data, headers=headers, method="POST")
            with urllib.request.urlopen(req, timeout=timeout) as r:
                if 200 <= r.status < 300:          # 보통 204 (내용 없음)
                    return True, ""
                err = f"HTTP {r.status}"
        except urllib.error.HTTPError as e:
            err = f"HTTPError: {e}"
            if e.code == 429:
                try:
                    wait = float(json.loads(e.read().decode("utf-8"))["retry_after"]) + 0.5
                except Exception:
                    wait = 5
            elif 400 <= e.code < 500:
                return False, err           # 웹훅 주소가 틀렸거나 지워진 경우: 다시 보내도 안 된다
        except Exception as e:
            err = f"{e.__class__.__name__}: {str(e)[:100]}"
        if i < tries - 1:
            time.sleep(min(wait, MAX_WAIT))
    if tries > 1:
        err += f" ({tries}번 시도)"
    return False, err


def telegram_post(token, chat, text, png=None, timeout=10, tries=TRIES):
    if png is None:
        return post(f"https://api.telegram.org/bot{token}/sendMessage",
                    json.dumps({"chat_id": chat, "text": text}).encode("utf-8"),
                    {"Content-Type": "application/json"}, timeout=timeout, tries=tries)
    b = uuid.uuid4().hex
    parts = [f'--{b}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode("utf-8")
             for k, v in (("chat_id", str(chat)), ("caption", text[:1024]))]
    parts.append(f'--{b}\r\nContent-Disposition: form-data; name="photo"; filename="qr.png"\r\n'
                 f'Content-Type: image/png\r\n\r\n'.encode("utf-8") + png + b"\r\n")
    parts.append(f"--{b}--\r\n".encode("utf-8"))
    return post(f"https://api.telegram.org/bot{token}/sendPhoto", b"".join(parts),
                {"Content-Type": f"multipart/form-data; boundary={b}"}, timeout=timeout, tries=tries)


def notify(text, png=None, timeout=10, tries=TRIES):
    """설정된 곳(텔레그램·디스코드)에 동시에 보내고 모두 끝날 때까지 기다린다.
    돌려주는 값: (한 곳이라도 성공, 설명). 설명은 '텔레그램 실패: …' 처럼 실패한 곳만 적는다.
    출처 표시([팝콘] 등)는 부르는 쪽에서 붙인다. 아무것도 설정 안 됐으면 (False, '알림 설정이 없어요')."""
    tok, chat, hook = keys()
    text = tag() + text
    jobs = []
    if tok and chat:
        jobs.append(("텔레그램", lambda: telegram_post(tok, chat, text, png, timeout, tries)))
    if to_owner(text, png) and owner_keys() != (tok, chat):     # 같은 봇이면 두 번 보내지 않는다
        otok, ochat = owner_keys()
        jobs.append(("가원 님 텔레그램", lambda: telegram_post(otok, ochat, text, None, timeout, tries)))
    if hook:
        jobs.append(("디스코드", lambda: discord_post(hook, text, png, timeout + 10 if png else timeout, tries)))
    if not jobs:
        return False, "알림 설정(텔레그램·디스코드)이 없어요"
    results = {}

    def run(name, fn):
        results[name] = fn()
    ths = [threading.Thread(target=run, args=j, daemon=True) for j in jobs[1:]]
    for t in ths:
        t.start()
    run(*jobs[0])
    for t in ths:
        t.join()
    ok = any(r[0] for r in results.values())
    bad = [f"{n} 실패: {r[1]}" for n, r in results.items() if not r[0]]
    return ok, " / ".join(bad)


def where():
    """기록용: 지금 알림이 가는 곳 (예: '텔레그램·디스코드')."""
    return "·".join(n for n, on in (("텔레그램", tg_on()), ("디스코드", dc_on())) if on) or "없음"
