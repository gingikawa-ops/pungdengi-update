# -*- coding: utf-8 -*-
"""크롬 녹화기 — 크롬에서 하는 작업을 '코드'로 기록하는 프로그램 (카니 [크롬 작업 녹화]를 따로 뗀 것, 2026-11-29)

- [크롬 열기]  : 녹화기 전용 크롬을 띄움 (평소 쓰는 크롬과 따로, 로그인은 이 크롬에 한 번 하면 남음)
- 마우스 아래   : 크롬에서 마우스를 올린 요소가 실시간으로 '요소 정보 + 자동화 코드'로 보임 (빨간 테두리로 표시)
- [● 녹화 시작] : 클릭·입력·선택·키·페이지 이동·새 창·알림창, 그리고 마우스를 0.7초 이상 멈춘 곳(올려둠)을 순서대로 기록
                  동작 뒤 화면이 바뀌면 화면 구조(txt)·사진(jpg)도 저장
- [■ 녹화 끝내기]: 녹화\\날짜_시각\\ 폴더(기록.txt · 코드.py · 동작.json · 화면_NN.txt/jpg)와 같은 이름의 .zip 을 만듦
                  → zip 을 Claude 에게 보내면 그대로 읽고 자동화를 만들 수 있음
- 비밀번호 칸의 값·누른 글자는 기록하지 않음, 10자리 넘는 숫자는 '숫자n자리'로 가림, 주민등록번호 뒷자리는 가림

필요: 파이썬 3.10+, 'pip install playwright' (크롬이 없으면 'python -m playwright install chromium')
"""
import datetime as dt
import json
import os
import queue
import re
import secrets
import shutil
import subprocess
import sys
import threading
import time
import tkinter as tk
import urllib.request
import zipfile
from pathlib import Path
from tkinter import messagebox, ttk

HERE = Path(sys.executable).resolve().parent if getattr(sys, "frozen", False) else Path(__file__).resolve().parent
OUT_DIR = HERE / "녹화"
PROFILE = HERE / "크롬프로필"
CDP_PORT = 9555
FONT = "맑은 고딕"

# ---------------------------------------------------------------- 페이지에 넣는 스크립트
# 마우스 아래 요소(실시간) + 녹화 동작(클릭·입력·키·제출) + 마우스를 멈춘 곳(올려둠)을 파이썬으로 보냄
JS_REC = r"""(name) => {
  window.__recFn = name;
  if (document.__recOn) return; document.__recOn = 1;
  const sq = v => String(v == null ? '' : v).replace(/\s+/g, ' ').trim();
  const mask = v => sq(v).replace(/(\d{6})-?([1-8])\d{6}/g, '$1-$2******').replace(/\d{10,}/g, m => '숫자' + m.length + '자리');
  const cut = (v, n) => { v = mask(v); return v.length > n ? v.slice(0, n) + '…' : v; };
  const SECRET = /pass|pwd|passwd|(^|[^a-z])pw([^a-z]|$)|비밀|암호|cert|pin(no|num)?$|secur|keypad|nxkey|touchen/i;
  const secret = e => e && (e.type === 'password' || SECRET.test([e.id, e.name, typeof e.className === 'string' ? e.className : '', e.getAttribute && e.getAttribute('autocomplete')].join(' ')));
  const esc = s => (window.CSS && CSS.escape) ? CSS.escape(s) : s;
  const path = e => { const parts = [];
    for (let x = e; x && x.nodeType === 1 && parts.length < 7; x = x.parentElement) {
      let s = x.tagName.toLowerCase();
      if (x.id) { parts.unshift(s + '#' + esc(x.id)); break; }
      const cls = typeof x.className === 'string' ? x.className.trim().split(/\s+/).filter(Boolean).slice(0, 2) : [];
      if (cls.length) s += '.' + cls.map(esc).join('.');
      const p = x.parentElement;
      if (p) { const sib = [...p.children].filter(c => c.tagName === x.tagName); if (sib.length > 1) s += ':nth-of-type(' + (sib.indexOf(x) + 1) + ')'; }
      parts.unshift(s); }
    return parts.join(' > '); };
  const label = e => { try {
      if (e.labels && e.labels.length) return cut(e.labels[0].innerText, 40);
      const tr = e.closest('tr'); if (tr) { const th = tr.querySelector('th'); if (th && th !== e) return cut(th.innerText, 40); }
      const t = e.getAttribute('title') || e.getAttribute('aria-label') || e.placeholder; if (t) return cut(t, 40);
    } catch (x) {} return ''; };
  const html = e => { try { let h = e.outerHTML || '';
      if (h.length > 500 && e.children.length) h = h.slice(0, h.indexOf('>') + 1) + ' …(안쪽 ' + e.children.length + '개)… </' + e.tagName.toLowerCase() + '>';
      h = h.replace(/\s(value)="[^"]*"/gi, ' $1="…"').replace(/(\s(?:href|src|action)="[^"?]*)\?[^"]*"/gi, '$1?…"'); return cut(h, 500); } catch (x) { return ''; } };
  const info = e => { const r = e.getBoundingClientRect();
    return { tag: e.tagName.toLowerCase(), id: e.id || '', name: e.getAttribute('name') || '', type: e.getAttribute('type') || '',
      cls: typeof e.className === 'string' ? e.className.trim().slice(0, 80) : '', role: e.getAttribute('role') || '',
      text: cut(e.innerText || (e.tagName === 'INPUT' && /button|submit/.test(e.type) ? e.value : '') || e.getAttribute('aria-label') || e.title || e.alt || '', 80),
      label: label(e), placeholder: cut(e.placeholder || '', 40), href: e.href ? String(e.href).replace(/[?#].*$/, '') : '',
      sel: path(e), html: html(e), secret: !!secret(e), rect: [Math.round(r.left), Math.round(r.top), Math.round(r.width), Math.round(r.height)] }; };
  const send = ev => { try { const f = window[window.__recFn]; if (typeof f !== 'function') return;
      ev.url = location.href.replace(/[?#].*$/, '') + (location.hash ? ' #' + location.hash.slice(1, 60) : ''); ev.top = window === window.top;
      ev.title = document.title; f(JSON.stringify(ev)); } catch (x) {} };
  // 빨간 테두리 (마우스 아래 요소 표시, 클릭을 막지 않음)
  let box = null;
  const show = e => { if (!window.__recHL) { if (box) box.style.display = 'none'; return; }
    if (!box) { box = document.createElement('div'); box.id = '__recBox';
      box.style.cssText = 'position:fixed;z-index:2147483647;pointer-events:none;border:2px solid #e5484d;background:rgba(229,72,77,.08);border-radius:3px;transition:all .05s';
      (document.body || document.documentElement).appendChild(box); }
    const r = e.getBoundingClientRect(); box.style.display = 'block';
    box.style.left = r.left + 'px'; box.style.top = r.top + 'px'; box.style.width = r.width + 'px'; box.style.height = r.height + 'px'; };
  const CLICK = 'button,a,input,select,textarea,label,summary,[role=button],[role=tab],[role=menuitem],[role=option],[role=link],[role=checkbox],[role=radio],[onclick],li,td,th';
  let last = null, dwell = null;
  const big = e => { const r = e.getBoundingClientRect(); return /^(HTML|BODY)$/.test(e.tagName) || r.width * r.height > innerWidth * innerHeight * 0.4; };
  document.addEventListener('mousemove', e => { const t = e.target; if (!t || t.nodeType !== 1 || t.id === '__recBox') return;
    if (t === last) return; last = t;               // 요소가 바뀔 때만 (바뀌는 건 자주 없어서 따로 줄이지 않음)
    show(t); send({ k: 'hover', el: info(t), x: Math.round(e.clientX), y: Math.round(e.clientY) });
    clearTimeout(dwell);
    const c = t.closest(CLICK) || t;
    if (!big(c)) dwell = setTimeout(() => { if (last === t) send({ k: 'dwell', el: info(c) }); }, 700); }, true);   // 화면 전체·큰 칸은 '올려둠' 안 남김
  window.addEventListener('scroll', () => { if (last) show(last); }, true);
  document.addEventListener('click', e => { const t = e.target; if (!t || t.nodeType !== 1) return;
    const c = t.closest(CLICK) || t;
    const ev = { k: 'click', el: info(c), x: Math.round(e.clientX), y: Math.round(e.clientY) };
    if (c !== t) ev.inner = info(t);
    if (c.tagName === 'INPUT' && /checkbox|radio/.test(c.type)) ev.checked = c.checked;
    send(ev); }, true);
  document.addEventListener('change', e => { const t = e.target; if (!t || t.nodeType !== 1) return;
    const ev = { k: 'change', el: info(t) };
    if (secret(t)) ev.value = '(비밀번호 칸 — 기록 안 함)';
    else if (t.tagName === 'SELECT') { const o = t.options[t.selectedIndex]; ev.value = cut(o ? o.text : t.value, 80); ev.optValue = cut(t.value, 80); }
    else if (/checkbox|radio/.test(t.type)) ev.value = t.checked ? '체크함' : '체크 끔';
    else if (t.type === 'file') ev.value = '(파일 ' + (t.files ? t.files.length : 0) + '개)';
    else ev.value = cut(t.value, 80);
    send(ev); }, true);
  document.addEventListener('keydown', e => { if (!['Enter', 'Escape', 'Tab', 'F1', 'F2', 'F3', 'F4', 'F5', 'F6', 'F7', 'F8', 'F9', 'F10', 'F11', 'F12'].includes(e.key)) return;
    const t = e.target && e.target.nodeType === 1 ? e.target : document.body;
    send({ k: 'key', key: (e.ctrlKey ? 'Control+' : '') + (e.altKey ? 'Alt+' : '') + (e.shiftKey ? 'Shift+' : '') + e.key, el: info(t) }); }, true);
  document.addEventListener('submit', e => { send({ k: 'submit', el: info(e.target) }); }, true);
}"""

# 화면 구조만 (보이는 단추·입력칸·탭·표 제목). 숫자 든 글·긴 글은 '•'
JS_SNAPSHOT = r"""() => {
  const vis = e => { const r = e.getBoundingClientRect(); return r.width > 0 && r.height > 0; };
  const mask = v => { v = String(v || '').replace(/\s+/g, ' ').trim(); return (v.length > 30 || /\d{3,}/.test(v)) ? '•' : v; };
  const desc = e => { const r = e.getBoundingClientRect();
    return `${e.tagName.toLowerCase()}${e.id ? '#' + e.id : ''}${e.className && typeof e.className === 'string' ? '.' + e.className.trim().split(/\s+/).slice(0, 3).join('.') : ''}`
      + ` [${Math.round(r.left)},${Math.round(r.top)} ${Math.round(r.width)}x${Math.round(r.height)}]`; };
  const L = ['제목: ' + mask(document.title) + ' / 주소: ' + location.href.replace(/[?#].*$/, '')];
  document.querySelectorAll('button, a, input, select, textarea, [role=tab], [role=button], li, th, h1, h2, h3, label').forEach(e => {
    if (!vis(e) || e.id === '__recBox') return;
    const t = (e.value !== undefined && e.tagName === 'INPUT') ? ((e.type === 'password' || /pass|pwd|비밀|암호|cert/i.test((e.id || '') + ' ' + (e.name || ''))) ? '(비밀번호칸)' : '값=' + mask(e.value) + (e.placeholder ? ' 안내=' + mask(e.placeholder) : ''))
              : mask(e.innerText);
    if (!t && !e.id) return;
    if (e.tagName === 'LI' && e.children.length > 3) return;
    L.push(desc(e) + '  ' + t);
  });
  return L.slice(0, 3000).join('\n');
}"""

RRN = re.compile(r"(\d{6})-?([1-8])\d{6}")


def mask_text(s):
    return RRN.sub(r"\1-\2******", str(s or ""))


# ---------------------------------------------------------------- 코드로 바꾸기 (Playwright 파이썬)
def _q(s):
    return json.dumps(str(s), ensure_ascii=False)


def locator_code(el, frame_name=""):
    """요소 정보 → page.locator(...) 코드 (가장 안정적인 것부터: id → 이름 → 역할+글자 → 칸 이름 → CSS 경로)"""
    el = el or {}
    base = f"page.frame(name={_q(frame_name)})" if frame_name else "page"
    tag, text = el.get("tag", ""), (el.get("text") or "").replace("…", "")
    eid = el.get("id") or ""
    if eid and not re.search(r"\d{6,}|__", eid):              # 매번 바뀌는 id(긴 숫자 등)는 안 씀
        css = "#" + eid if re.fullmatch(r"[A-Za-z_][\w-]*", eid) else f'[id="{eid}"]'
        return f"{base}.locator({_q(css)})"
    if el.get("name"):
        return f"{base}.locator({_q(tag + '[name=' + chr(34) + el['name'] + chr(34) + ']')})"
    role = el.get("role") or {"button": "button", "a": "link", "select": "combobox", "textarea": "textbox"}.get(tag) \
        or ("button" if tag == "input" and el.get("type") in ("button", "submit") else "") \
        or ("checkbox" if el.get("type") == "checkbox" else "") or ("radio" if el.get("type") == "radio" else "")
    if role and text and len(text) <= 30:
        return f"{base}.get_by_role({_q(role)}, name={_q(text)})"
    if tag in ("input", "textarea", "select") and el.get("label"):
        return f"{base}.get_by_label({_q(el['label'])})"
    if tag in ("input", "textarea") and el.get("placeholder"):
        return f"{base}.get_by_placeholder({_q(el['placeholder'])})"
    if text and len(text) <= 30 and tag in ("li", "td", "th", "span", "div", "label", "summary", "p", "strong", "em"):
        return f"{base}.get_by_text({_q(text)}, exact=True)"
    return f"{base}.locator({_q(el.get('sel') or tag)})"


def action_code(ev, frame_name=""):
    k, el = ev.get("k"), ev.get("el") or {}
    loc = locator_code(el, frame_name)
    if k == "click":
        if "checked" in ev:
            return f"{loc}.{'check' if ev['checked'] else 'uncheck'}()"
        return f"{loc}.click()"
    if k == "change":
        if el.get("secret"):
            return f"{loc}.fill(비밀번호)   # 비밀번호 칸 (값은 기록 안 함)"
        if el.get("tag") == "select":
            return f"{loc}.select_option(label={_q(ev.get('value', ''))})"
        if el.get("type") in ("checkbox", "radio"):
            return f"# {loc} → {ev.get('value', '')}"
        if el.get("type") == "file":
            return f"{loc}.set_input_files([...])   # {ev.get('value', '')}"
        return f"{loc}.fill({_q(ev.get('value', ''))})"
    if k == "key":
        return f"{loc}.press({_q(ev.get('key', ''))})"
    if k == "submit":
        return f"# {loc} 제출(submit)"
    if k in ("hover", "dwell"):
        return f"{loc}.hover()"
    return ""


def el_desc(el):
    if not el:
        return ""
    s = el.get("tag", "")
    if el.get("id"):
        s += "#" + el["id"]
    for key, lab in (("name", "name"), ("type", "type"), ("role", "role")):
        if el.get(key):
            s += f" {lab}={el[key]}"
    if el.get("text"):
        s += f'  "{el["text"]}"'
    if el.get("label"):
        s += f"  (칸 이름: {el['label']})"
    return s


# ---------------------------------------------------------------- 크롬
def find_chrome():
    cands = []
    for base in (os.environ.get("ProgramFiles", ""), os.environ.get("ProgramFiles(x86)", ""), os.environ.get("LOCALAPPDATA", "")):
        if base:
            cands.append(Path(base) / "Google" / "Chrome" / "Application" / "chrome.exe")
    for base in (os.environ.get("ProgramFiles(x86)", ""), os.environ.get("ProgramFiles", "")):
        if base:
            cands.append(Path(base) / "Microsoft" / "Edge" / "Application" / "msedge.exe")
    for c in cands:
        if c.exists():
            return str(c)
    try:                                              # Playwright 가 받아 둔 크롬
        from playwright.sync_api import sync_playwright
        with sync_playwright() as p:
            ex = p.chromium.executable_path
            if ex and os.path.exists(ex):
                return ex
    except Exception:
        pass
    return ""


def cdp_alive():
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{CDP_PORT}/json/version", timeout=1) as r:
            return r.status == 200
    except Exception:
        return False


RUNNING = [          # (이름, 평소 프로필 폴더)
    ("크롬", r"%LOCALAPPDATA%\Google\Chrome\User Data"),
    ("엣지", r"%LOCALAPPDATA%\Microsoft\Edge\User Data"),
    ("웨일", r"%LOCALAPPDATA%\Naver\Naver Whale\User Data"),
]
ATTACH_HELP = (
    "연결할 수 있는 브라우저가 없어요.\n\n"
    "평소 쓰는 브라우저는 안전을 위해 기본적으로 다른 프로그램의 연결을 막아요. 이렇게 허용해 주세요.\n\n"
    "1. 녹화할 브라우저의 주소창에 입력\n"
    "   크롬: chrome://inspect/#remote-debugging\n"
    "   엣지: edge://inspect/#remote-debugging\n"
    "   웨일: whale://inspect/#remote-debugging\n"
    "2. 'Allow remote debugging for this browser instance' 켜기\n"
    "3. 다시 [켜진 브라우저 연결] → 브라우저에 뜨는 창에서 [허용]\n\n"
    "이 항목이 없는 브라우저는 연결할 수 없으니 [전용 크롬 열기]를 쓰세요.\n"
    "켜 두면 다른 프로그램도 연결을 요청할 수 있으니, 녹화가 끝나면 다시 꺼 주세요.")


def port_open(port):
    import socket
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.5):
            return True
    except OSError:
        return False


def find_running(dirs=None):
    """원격 디버깅을 허용해 둔, 켜져 있는 브라우저 [(이름, 연결 주소, 포트)]."""
    out = []
    for name, d in dirs or RUNNING:
        try:
            lines = (Path(os.path.expandvars(d)) / "DevToolsActivePort").read_text(encoding="utf-8").split()
            port, path = int(lines[0]), lines[1]
        except (OSError, ValueError, IndexError):
            continue
        if port_open(port):              # 꺼진 브라우저가 남긴 파일이면 건너뜀
            out.append((name, f"ws://127.0.0.1:{port}{path}", port))
    return out


def open_chrome(url="https://www.google.com/"):
    if cdp_alive():
        return True, "이미 열려 있음"
    exe = find_chrome()
    if not exe:
        return False, "크롬(또는 엣지)을 찾지 못했습니다."
    PROFILE.mkdir(parents=True, exist_ok=True)
    flags = 0x00000008 | 0x00000200 if os.name == "nt" else 0     # 녹화기를 꺼도 크롬은 그대로
    subprocess.Popen([exe, f"--remote-debugging-port={CDP_PORT}", f"--user-data-dir={PROFILE}", "--no-first-run",
                      "--no-default-browser-check", "--window-size=1500,950", "--lang=ko-KR", url],
                     close_fds=True, creationflags=flags, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL)
    for _ in range(75):
        if cdp_alive():
            return True, os.path.basename(exe)
        time.sleep(0.2)
    return False, "크롬이 켜졌지만 연결이 안 됩니다. 크롬을 모두 닫고 다시 해 주세요."


# ---------------------------------------------------------------- 녹화 엔진 (뒤 스레드 하나에서 Playwright)
class Engine:
    MAX_SNAPS = 100
    SETTLE = 1.0

    def __init__(self, ui_q, name="녹화기 크롬", endpoint=None, port=None):
        self.name, self.endpoint, self.port = name, endpoint, port     # endpoint가 있으면 켜진 브라우저에 연결
        self.ui = ui_q                              # 화면으로 보내는 것: ("hover", dict) / ("step", 글, 코드) / ("state", 글) / ("done", 폴더)
        self.cmd = queue.Queue()                    # 화면에서 오는 것: "rec_on" / "rec_off" / "hl_on" / "hl_off" / "quit"
        self.rec = False
        self.hl = True
        self.thread = threading.Thread(target=self._run, daemon=True)
        self._q = []
        self._pages = []
        self._last_snap = {}
        self._dirty = {}
        self._last_dwell = None

    def start(self):
        self.thread.start()

    # -- 녹화 파일
    def _begin(self):
        self.started = dt.datetime.now()
        self.d = OUT_DIR / self.started.strftime("%Y%m%d_%H%M%S")
        self.d.mkdir(parents=True, exist_ok=True)
        self.steps, self.snaps, self.events = 0, 0, []
        self._last_snap, self._dirty = {}, {}
        self._w("기록.txt", f"크롬 녹화 — {self.started:%Y-%m-%d %H:%M:%S} 시작\n"
                "(창n = 녹화 중 본 크롬 창·탭 순서. ▶ 화면 저장 = 그 뒤 화면 구조 화면_NN.txt 와 사진 .jpg)\n"
                "(비밀번호 칸 값은 기록하지 않음, 10자리 넘는 숫자·주민번호 뒷자리는 가림)\n")
        self._w("코드.py", "# 크롬 녹화기가 만든 Playwright 코드 (그대로 돌리기보다 Claude 가 자동화를 만들 때 참고)\n"
                f"# {self.started:%Y-%m-%d %H:%M:%S}\n# page = 녹화한 크롬 탭, 창이 바뀌면 '# 창n' 줄 참고\n\n")
        for i, pg in enumerate(self._pages):
            if not pg.is_closed() and pg.url.startswith("http"):
                self._w("기록.txt", f"창{i + 1} (녹화 시작 때 열려 있음): {self._url(pg.url)}")
                self._snap(i + 1, "녹화 시작 때 화면")
        self._w("기록.txt", "")

    def _end(self):
        for n in list(self._dirty):
            self._snap(n, "마지막 화면")
        self._dirty = {}
        self._w("기록.txt", f"\n{dt.datetime.now():%H:%M:%S} 녹화 끝 — 동작 {self.steps}개, 화면 {self.snaps}개")
        (self.d / "동작.json").write_text(json.dumps(self.events, ensure_ascii=False, indent=1), encoding="utf-8")
        z = self.d.with_suffix(".zip")
        with zipfile.ZipFile(z, "w", zipfile.ZIP_DEFLATED) as zf:
            for f in sorted(self.d.iterdir()):
                zf.write(f, f"{self.d.name}/{f.name}")
        self.ui.put(("done", str(z), self.steps, self.snaps))

    def _w(self, fname, line):
        try:
            with open(self.d / fname, "a", encoding="utf-8") as f:
                f.write(line + "\n")
        except Exception:
            pass

    @staticmethod
    def _url(u):
        return re.sub(r"\?.*?(?=#|$)", "?…", str(u or ""))[:200]

    def _no(self, pg):
        for i, x in enumerate(self._pages):
            if x is pg:
                return i + 1
        self._pages.append(pg)
        return len(self._pages)

    def _watch(self, pg):
        self._no(pg)
        pg.on("framenavigated", lambda fr, pg=pg: fr.parent_frame is None and self._q.append((time.time(), "nav", (pg, fr.url))))
        pg.on("dialog", lambda dg, pg=pg: self._q.append((time.time(), "dialog", (pg, dg.type, dg.message))))
        pg.on("close", lambda pg=pg: self._q.append((time.time(), "close", (pg,))))

    def _inject(self, pg):
        for fr in pg.frames:
            try:
                fr.evaluate(self.script)
                fr.evaluate(f"() => {{ window.__recHL = {'true' if self.hl else 'false'}; }}")
            except Exception:
                pass

    def _set_hl(self):
        for pg in self._pages:
            if pg.is_closed():
                continue
            for fr in pg.frames:
                try:
                    fr.evaluate(f"() => {{ window.__recHL = {'true' if self.hl else 'false'}; const b = document.getElementById('__recBox'); if (b && !window.__recHL) b.style.display = 'none'; }}")
                except Exception:
                    pass

    def _on_js(self, source, payload):
        try:
            self._q.append((time.time(), "js", (source.get("page"), source.get("frame"), json.loads(payload))))
        except Exception:
            pass

    def _snap(self, n, why):
        if self.snaps >= self.MAX_SNAPS or n > len(self._pages):
            return
        pg = self._pages[n - 1]
        if pg.is_closed() or pg.url.startswith(("about:", "chrome:", "devtools:", "chrome-extension:")):
            return
        parts = []
        for k, fr in enumerate(pg.frames[:8]):
            try:
                parts.append(f"===== 프레임 {k}: {fr.url.split('?')[0][:120]}" + (f" (name={fr.name})" if fr.name else "") + "\n" + fr.evaluate(JS_SNAPSHOT))
            except Exception as e:
                parts.append(f"===== 프레임 {k}: 못 읽음 ({str(e)[:60]})")
        txt = mask_text("\n".join(parts))
        if self._last_snap.get(n) == txt:
            return
        self._last_snap[n] = txt
        self.snaps += 1
        nm = f"화면_{self.snaps:02d}"
        (self.d / f"{nm}.txt").write_text(f"창{n} {why}\n주소: {self._url(pg.url)}\n" + txt, encoding="utf-8")
        shot = ""
        try:
            pg.evaluate("() => { const b = document.getElementById('__recBox'); if (b) b.style.display = 'none'; }")
            pg.screenshot(path=str(self.d / f"{nm}.jpg"), type="jpeg", quality=60, timeout=6000)
            shot = " + .jpg"
        except Exception:
            pass
        self._w("기록.txt", f"      ▶ 화면 저장: {nm}.txt{shot}  (창{n} {why})")
        self.ui.put(("step", f"      ▶ 화면 저장 {nm}", ""))

    def _handle(self, t, kind, val):
        ts = dt.datetime.fromtimestamp(t).strftime("%H:%M:%S")
        if kind == "js":
            pg, fr, ev = val
            n = self._no(pg) if pg is not None else 0
            k = ev.get("k")
            fname = (getattr(fr, "name", "") or "") if (fr is not None and not ev.get("top")) else ""
            if k == "hover":
                ev["code"] = locator_code(ev.get("el"), fname)
                ev["frame"] = "맨 위" if ev.get("top") else ("안쪽 프레임" + (f" name={fname}" if fname else ""))
                ev["win"] = n
                self.ui.put(("hover", ev))
                return
            if not self.rec:
                return
            el = ev.get("el") or {}
            key_ = (n, el.get("sel"))
            if k == "dwell":                          # 같은 곳을 또 올려둔 것·방금 누른 곳에 머문 것은 안 남김
                if key_ == self._last_dwell:
                    return
                self._last_dwell = key_
            else:
                self._last_dwell = key_
            self.steps += 1
            what = {"click": "클릭", "change": "입력/선택", "key": "키", "submit": "제출", "dwell": "마우스 올려둠"}.get(k, k)
            code = action_code(ev, fname)
            head = f"[{ts}] #{self.steps} 창{n} {what}" + (f" [{ev.get('key')}]" if k == "key" else "") + "  " + el_desc(el)
            if k == "change":
                head += f"  → 값: {ev.get('value', '')}"
            lines = [head, f"      코드: {code}", f"      선택자: {el.get('sel', '')}",
                     f"      프레임: {'맨 위' if ev.get('top') else '안쪽 프레임' + (f' name={fname}' if fname else '')}  {self._url(ev.get('url'))}"]
            if ev.get("inner") and ev["inner"].get("sel") != el.get("sel"):
                lines.append(f"      실제 누른 곳: {el_desc(ev['inner'])}  /  {ev['inner'].get('sel', '')}")
            if k == "click":
                lines.append(f"      위치: 화면 x={ev.get('x')} y={ev.get('y')} / 요소 {el.get('rect')}")
            if el.get("html"):
                lines.append(f"      HTML: {el['html']}")
            self._w("기록.txt", mask_text("\n".join(lines)))
            self._w("코드.py", mask_text(f"{code}   # #{self.steps} 창{n} {what} {el.get('text') or el.get('label') or ''}".rstrip()))
            self.events.append(dict(ev, n=self.steps, win=n, t=ts, code=code, frame_name=fname))
            self.ui.put(("step", f"#{self.steps} 창{n} {what}  {el_desc(el)[:70]}", code))
            if k != "dwell":
                self._dirty[n] = t
        elif kind == "nav":
            pg, url = val
            n = self._no(pg)
            if not str(url).startswith("http"):
                return
            self._inject(pg)
            if self.rec:
                self._w("기록.txt", f"[{ts}] 창{n} 페이지 이동 → {self._url(url)}")
                self._w("코드.py", f"# 창{n} 페이지 이동 → page.goto({_q(self._url(url))})")
                self.events.append({"k": "nav", "win": n, "t": ts, "url": self._url(url)})
                self.ui.put(("step", f"창{n} 페이지 이동 → {self._url(url)[:80]}", ""))
                self._dirty[n] = t
        elif kind == "page":
            pg = val[0]
            n = self._no(pg)
            self._watch(pg)
            self._inject(pg)
            if self.rec:
                self._w("기록.txt", f"[{ts}] 새 창(팝업) 열림 → 창{n}  {self._url(pg.url)}")
                self._w("코드.py", f"# 새 창 열림 → 창{n} (with page.expect_popup() as pi: ...  page{n} = pi.value)")
                self.events.append({"k": "popup", "win": n, "t": ts, "url": self._url(pg.url)})
                self.ui.put(("step", f"새 창 열림 → 창{n}", ""))
                self._dirty[n] = t
        elif kind == "dialog":
            pg, typ, msg = val
            n = self._no(pg)
            if self.rec:
                m = mask_text(msg)[:300]
                self._w("기록.txt", f"[{ts}] 창{n} 알림창({typ}) 뜸: {m!r}")
                self._w("코드.py", f"# 알림창({typ}): {m[:80]!r} → page.on('dialog', lambda d: d.accept())")
                self.events.append({"k": "dialog", "win": n, "t": ts, "type": typ, "message": m})
                self.ui.put(("step", f"창{n} 알림창: {m[:60]}", ""))
        elif kind == "close":
            n = self._no(val[0])
            self._dirty.pop(n, None)
            if self.rec:
                self._w("기록.txt", f"[{ts}] 창{n} 닫힘")

    def _run(self):
        try:
            from playwright.sync_api import sync_playwright
        except Exception:
            self.ui.put(("state", "playwright 가 없습니다. 명령창에서  pip install playwright  를 먼저 해 주세요."))
            return
        try:
            with sync_playwright() as p:
                # 켜진 브라우저는 사용자가 [허용]을 누를 시간이 필요하다
                br = p.chromium.connect_over_cdp(self.endpoint or f"http://127.0.0.1:{CDP_PORT}",
                                                 timeout=60000 if self.endpoint else 15000)
                ctx = br.contexts[0] if br.contexts else None
                if ctx is None:
                    raise RuntimeError("크롬 창을 찾지 못했습니다")
                name = "__rec" + secrets.token_hex(4)
                ctx.expose_binding(name, self._on_js)
                self.script = f"({JS_REC})({json.dumps(name)})"
                ctx.add_init_script(self.script)
                ctx.on("page", lambda pg: self._q.append((time.time(), "page", (pg,))))
                for pg in list(ctx.pages):
                    self._watch(pg)
                    self._inject(pg)
                self.ui.put(("state", f"{self.name} 연결됨 — 마우스를 올려 보세요"))
                while True:
                    try:
                        c = self.cmd.get_nowait()
                    except queue.Empty:
                        c = None
                    if c == "quit":
                        break
                    if c == "rec_on" and not self.rec:
                        self._begin()
                        self.rec = True
                    elif c == "rec_off" and self.rec:
                        self.rec = False
                        self._end()
                    elif c in ("hl_on", "hl_off"):
                        self.hl = c == "hl_on"
                        self._set_hl()
                    live = [x for x in self._pages if not x.is_closed()] or list(ctx.pages)
                    if not live:
                        time.sleep(0.2)
                        if not (port_open(self.port) if self.port else cdp_alive()):
                            raise RuntimeError("크롬이 닫혔습니다")
                        continue
                    try:
                        live[0].wait_for_timeout(80)        # 이 동안 크롬에서 온 이벤트를 받음
                    except Exception:
                        time.sleep(0.08)
                    q, self._q = self._q, []
                    for item in q:
                        try:
                            self._handle(*item)
                        except Exception as e:
                            if self.rec:
                                self._w("기록.txt", f"      (기록 중 오류: {str(e)[:80]})")
                    if self.rec:
                        now = time.time()
                        for n, t in list(self._dirty.items()):
                            if now - t >= self.SETTLE:
                                self._dirty.pop(n, None)
                                self._snap(n, "동작 뒤 화면")
                if self.rec:
                    self.rec = False
                    self._end()
                try:
                    br.close()                          # 연결만 끊음 (크롬은 그대로)
                except Exception:
                    pass
        except Exception as e:
            if self.rec:
                try:
                    self.rec = False
                    self._end()
                except Exception:
                    pass
            self.ui.put(("state", "연결 끊김: " + (str(e).splitlines()[0][:120] if str(e) else repr(e))))
        self.ui.put(("stopped",))


# ---------------------------------------------------------------- 화면
class App:
    def __init__(self, root):
        self.root = root
        root.title("크롬 녹화기")
        root.geometry("980x720")
        root.configure(background="#f5f6f8")
        self.ui = queue.Queue()
        self.eng = None
        st = ttk.Style()
        try:
            st.theme_use("clam")
        except Exception:
            pass
        st.configure(".", font=(FONT, 10))
        st.configure("Title.TLabel", font=(FONT, 11, "bold"), background="#f5f6f8")
        st.configure("Hint.TLabel", foreground="#6b7480", background="#f5f6f8")
        st.configure("TFrame", background="#f5f6f8")
        st.configure("TCheckbutton", background="#f5f6f8")

        top = ttk.Frame(root, padding=(12, 10))
        top.pack(fill="x")
        ttk.Button(top, text="크롬 열기", command=self.open_chrome).pack(side="left")
        self.rec_btn = ttk.Button(top, text="●  녹화 시작", command=self.toggle_rec, state="disabled")
        self.rec_btn.pack(side="left", padx=6)
        ttk.Button(top, text="녹화 폴더", command=lambda: self.open_path(OUT_DIR)).pack(side="left")
        self.hl_var = tk.BooleanVar(value=True)
        ttk.Checkbutton(top, text="마우스 아래 빨간 테두리", variable=self.hl_var, command=self.toggle_hl).pack(side="left", padx=14)
        self.state = ttk.Label(top, text="[크롬 열기]를 누르세요", style="Hint.TLabel")
        self.state.pack(side="right")

        ttk.Label(root, text="마우스 아래 (실시간)", style="Title.TLabel").pack(anchor="w", padx=12)
        self.live = tk.Text(root, height=11, font=("Consolas", 10), wrap="word", relief="solid", bd=1, background="#ffffff")
        self.live.pack(fill="x", padx=12, pady=(4, 6))
        lb = ttk.Frame(root)
        lb.pack(fill="x", padx=12)
        ttk.Button(lb, text="코드 복사", command=self.copy_code).pack(side="left")
        ttk.Label(lb, text="  크롬에서 마우스를 올린 요소의 정보와 자동화 코드가 바로 보입니다", style="Hint.TLabel").pack(side="left")

        ttk.Label(root, text="녹화된 동작", style="Title.TLabel").pack(anchor="w", padx=12, pady=(10, 0))
        self.steps = tk.Text(root, font=("Consolas", 10), wrap="none", relief="solid", bd=1, background="#ffffff")
        self.steps.pack(fill="both", expand=True, padx=12, pady=(4, 12))
        self.steps.tag_configure("code", foreground="#2a6fdb")
        self.steps.tag_configure("snap", foreground="#8a919a")
        self.cur_code = ""
        root.protocol("WM_DELETE_WINDOW", self.on_close)
        root.after(100, self.poll)
        if cdp_alive():                          # 녹화기 크롬이 이미 떠 있으면 바로 연결
            self.connect()

    def open_path(self, p):
        Path(p).mkdir(parents=True, exist_ok=True)
        try:
            os.startfile(str(p))
        except Exception:
            pass

    def open_chrome(self):
        ok, msg = open_chrome()
        if not ok:
            messagebox.showwarning("크롬 열기", msg)
            return
        self.connect()

    def connect(self):
        if self.eng is not None and self.eng.thread.is_alive():
            return
        self.eng = Engine(self.ui)
        self.eng.hl = self.hl_var.get()
        self.eng.start()
        self.rec_btn.config(state="normal", text="●  녹화 시작")
        self.state.config(text="크롬에 연결하는 중…")

    def toggle_rec(self):
        if self.eng is None or not self.eng.thread.is_alive():
            return
        if self.eng.rec:
            self.eng.cmd.put("rec_off")
            self.rec_btn.config(text="저장하는 중…", state="disabled")
        else:
            self.steps.delete("1.0", "end")
            self.eng.cmd.put("rec_on")
            self.rec_btn.config(text="■  녹화 끝내기")
            self.state.config(text="녹화 중 — 크롬에서 작업하세요")

    def toggle_hl(self):
        if self.eng is not None:
            self.eng.cmd.put("hl_on" if self.hl_var.get() else "hl_off")

    def copy_code(self):
        if self.cur_code:
            self.root.clipboard_clear()
            self.root.clipboard_append(self.cur_code)
            self.state.config(text="코드를 복사했습니다")

    def poll(self):
        try:
            while True:
                m = self.ui.get_nowait()
                if m[0] == "hover":
                    ev = m[1]
                    el = ev.get("el") or {}
                    self.cur_code = ev.get("code", "")
                    lines = [f"창{ev.get('win')}  {ev.get('frame')}   {mask_text(ev.get('url', ''))[:110]}",
                             f"요소     : {mask_text(el_desc(el))}",
                             f"코드     : {self.cur_code}",
                             f"선택자   : {el.get('sel', '')}",
                             f"위치     : x={ev.get('x')} y={ev.get('y')}  요소 {el.get('rect')}",
                             f"HTML     : {mask_text(el.get('html', ''))}"]
                    self.live.delete("1.0", "end")
                    self.live.insert("1.0", "\n".join(lines))
                elif m[0] == "step":
                    txt, code = m[1], m[2]
                    self.steps.insert("end", txt + "\n", ("snap",) if txt.strip().startswith("▶") else ())
                    if code:
                        self.steps.insert("end", "      " + code + "\n", ("code",))
                    self.steps.see("end")
                elif m[0] == "state":
                    self.state.config(text=m[1])
                elif m[0] == "done":
                    z, n, s = m[1], m[2], m[3]
                    self.rec_btn.config(text="●  녹화 시작", state="normal")
                    self.state.config(text=f"저장함: 동작 {n}개 · 화면 {s}개")
                    if messagebox.askyesno("녹화 끝", f"녹화를 저장했습니다. (동작 {n}개 · 화면 {s}개)\n\n{z}\n\n"
                                                       "이 zip 파일을 Claude 에게 보내면 됩니다.\n폴더를 열까요?"):
                        try:
                            subprocess.Popen(["explorer", "/select,", z])
                        except Exception:
                            self.open_path(Path(z).parent)
                elif m[0] == "stopped":
                    self.rec_btn.config(state="disabled", text="●  녹화 시작")
        except queue.Empty:
            pass
        self.root.after(60, self.poll)

    def on_close(self):
        if self.eng is not None and self.eng.thread.is_alive():
            if self.eng.rec and not messagebox.askyesno("닫기", "녹화 중입니다. 녹화를 저장하고 닫을까요?"):
                return
            self.eng.cmd.put("quit")
            self.eng.thread.join(8)
        self.root.destroy()


if __name__ == "__main__":
    root = tk.Tk()
    App(root)
    root.mainloop()
