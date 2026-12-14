"""예상 밖 화면을 스크린샷(jpg)과 HTML로 남기기 (팝콘·메가박스처럼 동기 Playwright를 쓰는 곳용).

각 프로그램 폴더의 '화면기록' 폴더에 저장하고, 실행기(launcher.pyw)가 2분마다 실행기록과 같이 올린다.
용량 제한: 같은 이유는 1분에 한 장, 하루 40장(이유 하나당 8장), HTML은 앞쪽 300KB, 폴더엔 최근 200개만.
네이버(비동기)는 naver_core.Worker.snapshot 이 같은 규칙으로 저장한다.
"""
import datetime
import re
import time
from pathlib import Path

GAP_SEC, DAY_MAX, PER_WHY, HTML_MAX, KEEP = 60, 40, 8, 300_000, 200
_at, _cnt = {}, {}


def save(page, folder, prefix, why, log=None):
    """page 화면을 folder/화면기록 에 저장. 실패해도 예외를 올리지 않는다. 저장했으면 파일 이름(확장자 빼고)."""
    try:
        if page is None or page.is_closed():
            return None
        now, today = time.time(), datetime.date.today().isoformat()
        key = (prefix, why)
        if now - _at.get(key, 0) < GAP_SEC:
            return None
        if _cnt.get((prefix, today), 0) >= DAY_MAX or _cnt.get((prefix, today, why), 0) >= PER_WHY:
            return None
        _at[key] = now
        _cnt[(prefix, today)] = _cnt.get((prefix, today), 0) + 1
        _cnt[(prefix, today, why)] = _cnt.get((prefix, today, why), 0) + 1
        d = Path(folder) / "화면기록"
        d.mkdir(parents=True, exist_ok=True)
        tag = re.sub(r"[^0-9A-Za-z가-힣]", "", why)[:20]
        stem = d / f"{prefix}_{datetime.datetime.now():%Y%m%d_%H%M%S}_{tag}"
        try:
            page.screenshot(path=str(stem) + ".jpg", type="jpeg", quality=50, timeout=5000)
        except Exception:
            pass
        try:
            head = f"<!-- 이유: {why} | 주소: {page.url} | {datetime.datetime.now():%Y-%m-%d %H:%M:%S} -->\n"
            Path(str(stem) + ".html").write_text(head + page.content()[:HTML_MAX], encoding="utf-8")
        except Exception:
            pass
        if log:
            log(f"📸 화면 저장 ({why}) → 화면기록/{stem.name}")
        files = sorted(d.glob("*"), key=lambda p: p.stat().st_mtime)
        for old in files[:-KEEP]:
            try:
                old.unlink()
            except OSError:
                pass
        return stem.name
    except Exception:
        return None
