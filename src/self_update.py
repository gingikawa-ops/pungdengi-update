"""배포용 풍뎅이 자동 업데이트 (2026-12-14).

배포용 exe로 켰을 때만(.배포판 표시가 있을 때만) app_main.py가 맨 먼저 부른다.
공개 저장소(코드만 있음)의 manifest.json과 내 파일을 견줘서, 다른 파일이 있으면 그 버전 zip을 받아 바꾼다.
- 바꾸는 건 manifest에 적힌 코드·목록 파일뿐. 설정·로그인·기록, secret_config.py·owner_config.py는 건드리지 않는다.
- 인터넷이 안 되거나 받은 파일이 이상하면 아무것도 바꾸지 않고 지금 코드로 그냥 켠다.
- 공개 저장소는 main이 바뀔 때마다 publish_share.py(.github/workflows/publish-share.yml)가 채운다.
"""
import datetime
import hashlib
import io
import json
import os
import re
import urllib.request
import zipfile
from pathlib import Path, PurePosixPath

REPO = "gingikawa-ops/pungdengi-update"
MANIFEST_URL = f"https://raw.githubusercontent.com/{REPO}/main/manifest.json"     # 5분쯤 늦을 수 있음 (GitHub이 저장해 둠)
# 늦지 않게: 먼저 main의 최신 커밋 번호를 묻고(저장 안 되는 주소), 그 번호가 박힌 주소로 manifest를 받는다
REFS_URL = f"https://github.com/{REPO}.git/info/refs?service=git-upload-pack"
API_URL = f"https://api.github.com/repos/{REPO}/commits/main"       # 위가 안 될 때 (PC당 1시간 60번까지)
PINNED_URL = "https://raw.githubusercontent.com/" + REPO + "/{head}/manifest.json"
ZIP_URL = "https://codeload.github.com/" + REPO + "/zip/{commit}"
SRC = Path(__file__).resolve().parent
HOME = SRC.parent
NEVER = {"secret_config.py", "owner_config.py"}     # 받는 사람·가원 님 열쇠: 절대 덮어쓰지 않는다
MAX_ZIP = 50 * 1024 * 1024


def log(msg):
    try:
        f = HOME / "업데이트기록.txt"
        old = f.read_text(encoding="utf-8").splitlines()[-200:] if f.exists() else []
        f.write_text("\n".join(old + [f"[{datetime.datetime.now():%Y-%m-%d %H:%M:%S}] {msg}"]) + "\n", encoding="utf-8")
    except OSError:
        pass


def fetch(url, timeout, limit, accept=None):
    headers = {"User-Agent": "pungdengi-updater", "Cache-Control": "no-cache"}
    if accept:
        headers["Accept"] = accept
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        data = r.read(limit + 1)
    if len(data) > limit:
        raise ValueError("너무 큰 파일")
    return data


def target(name):
    """manifest의 'src/…'·'icon.ico' -> 내 PC의 파일 경로. 이상한 이름이면 None."""
    p = PurePosixPath(name)
    if p.is_absolute() or any(x in ("", ".", "..") or ":" in x or "\\" in x for x in p.parts):
        return None
    if name == "icon.ico":
        return HOME / "icon.ico"
    if p.parts[0] != "src" or len(p.parts) < 2 or p.name in NEVER or p.name.startswith("."):
        return None
    return SRC.joinpath(*p.parts[1:])


def is_hex40(t):
    return len(t) == 40 and all(c in "0123456789abcdef" for c in t)


def latest_head():
    """공개 저장소 main의 지금 커밋 번호. 못 알아내면 None (그러면 조금 늦을 수 있는 주소를 쓴다)."""
    try:
        m = re.search(rb"([0-9a-f]{40}) refs/heads/main[\n\0 ]", fetch(REFS_URL, 4, 1024 * 1024))
        if m:
            return m.group(1).decode()
    except Exception:
        pass
    try:
        t = fetch(API_URL, 4, 1024, accept="application/vnd.github.sha").decode().strip()
        if is_hex40(t):
            return t
    except Exception:
        pass
    return None


def load_manifest(manifest_url):
    if manifest_url == MANIFEST_URL:
        head = latest_head()
        if head:
            try:
                return json.loads(fetch(PINNED_URL.format(head=head), 5, 1024 * 1024).decode("utf-8"))
            except Exception:
                pass
    return json.loads(fetch(manifest_url, 5, 1024 * 1024).decode("utf-8"))


def sha(data):
    return hashlib.sha256(data).hexdigest()


def run(manifest_url=MANIFEST_URL, zip_url=ZIP_URL):
    """새 코드를 받아서 바꿨으면 True. 배포용이 아니면 아무것도 안 한다."""
    if not (SRC / ".배포판").exists():
        return False
    try:
        m = load_manifest(manifest_url)
        commit, files = str(m["commit"]), dict(m["files"])
        if not is_hex40(commit):
            raise ValueError("이상한 버전 표시")
        todo = {}
        for name, want in files.items():
            dest = target(name)
            if dest is None:
                continue
            if not dest.exists() or sha(dest.read_bytes()) != want:
                todo[name] = (dest, want)
        if not todo:
            return False
        z = zipfile.ZipFile(io.BytesIO(fetch(zip_url.format(commit=commit), 30, MAX_ZIP)))
        inside = {n.split("/", 1)[1]: n for n in z.namelist() if "/" in n and not n.endswith("/")}
        new = {}
        for name, (dest, want) in todo.items():      # 전부 받아서 맞는지 본 다음에만 바꾼다
            data = z.read(inside[name])
            if sha(data) != want:
                raise ValueError(f"받은 파일이 달라요: {name}")
            new[dest] = data
        tmps = []
        for dest, data in new.items():
            dest.parent.mkdir(parents=True, exist_ok=True)
            tmp = dest.with_name(dest.name + ".새버전")
            tmp.write_bytes(data)
            tmps.append((tmp, dest))
        for tmp, dest in tmps:
            os.replace(tmp, dest)
        log(f"새 버전으로 바꿨어요: {m.get('version', commit[:7])} (파일 {len(new)}개: "
            + ", ".join(sorted(d.name for d in new)) + ")")
        return True
    except Exception as e:      # 업데이트가 안 돼도 프로그램은 켠다
        log(f"업데이트를 못 했어요 (지금 코드로 켜요): {type(e).__name__}: {e}")
        return False
