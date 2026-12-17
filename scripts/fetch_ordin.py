#!/usr/bin/env python3
"""전국 '도시계획 조례 / 군계획 조례'(현행)를 국가법령정보 공동활용 OPEN API(법제처)로 모아 data/ordin/ 에 저장합니다.

저장 결과
- data/ordin/index.json : 시·도 → 시·군·구 목록, 지자체별 조례 목록(조례명, 공포·시행일 등)
- data/ordin/<자치법규ID>.json : 조례 본문 (장·조 단위로 나눈 글)

- 인증키(OC)는 환경 변수 LAW_OC 로 받습니다. (GitHub Secrets 에 보관. 코드·로그에는 나타나지 않습니다)
- 전국에서 '도시계획', '군계획'이 이름에 들어간 현행 조례를 검색한 뒤, 조례명이
  '도시계획 조례' / '군계획 조례' / '도시·군계획 조례'로 끝나는 것만 고릅니다.
- 본문은 새 조례이거나 개정되어 일련번호가 바뀐 것만 다시 읽습니다.
- 접속이나 인증에 실패하면 기존 저장 내용은 그대로 둡니다.
"""
import json
import os
import re
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import quote

import requests
from bs4 import BeautifulSoup

sys.path.insert(0, str(Path(__file__).resolve().parent))
import fetch_minwon as fm          # 보안 연결 보조(중간 인증서 보완, TLS 1.2 보조)를 그대로 쓴다
import solar

BASE = os.environ.get("LAW_BASE", "https://www.law.go.kr")
SEARCH_URL = BASE + "/DRF/lawSearch.do"
SERVICE_URL = BASE + "/DRF/lawService.do"

OC = os.environ.get("LAW_OC", "").strip()
KEYWORDS = [k.strip() for k in os.environ.get("KEYWORDS", "도시계획,군계획").split(",") if k.strip()]
DISPLAY = int(os.environ.get("DISPLAY", "100"))                  # 사이트 최대값 100
MAX_PAGES = int(os.environ.get("MAX_PAGES", "40"))
SLEEP = float(os.environ.get("SLEEP", "0.5"))
MAX_SOLAR_FILES = int(os.environ.get("MAX_SOLAR_FILES", "700"))      # 한 번에 새로 내려받아 분석할 별표 파일 수 (나머지는 다음 수집 때)
MAX_SOLAR_BYTES = int(os.environ.get("MAX_SOLAR_BYTES", str(12 * 1024 * 1024)))  # 이보다 큰 파일은 분석하지 않는다
MAX_DETAIL = int(os.environ.get("MAX_DETAIL", "400"))            # 한 번에 본문을 새로 읽을 최대 조례 수
DATA_DIR = Path(os.environ.get("DATA_DIR", Path(__file__).resolve().parent.parent / "data"))
OUT_DIR = DATA_DIR / "ordin"
INDEX = OUT_DIR / "index.json"
FORMAT = 2                                                        # 본문 저장 형식 번호

KST = timezone(timedelta(hours=9))
NAME_RE = re.compile(r"(도시\s*[·ㆍ‧・.,]?\s*군\s*계획|도시\s*계획|군\s*계획)\s*조례\s*$")
SIDO_ORDER = ["서울", "부산", "대구", "인천", "광주", "대전", "울산", "세종", "경기", "강원", "충청북", "충북", "충청남", "충남",
              "전북", "전라북", "전남광주", "전라남", "전남", "경상북", "경북", "경상남", "경남", "제주"]


class ApiError(Exception):
    pass


def clean(s):
    return re.sub(r"\s+", " ", str(s if s is not None else "").replace("\xa0", " ")).strip()


def mask(text):
    return str(text).replace(OC, "***") if OC else str(text)


def to_iso(text):
    t = str(text or "")
    m = re.fullmatch(r"\s*(\d{4})(\d{2})(\d{2})\s*", t)
    if m:
        return "%s-%s-%s" % m.groups()
    m = re.findall(r"\d+", t)
    if len(m) >= 3:
        try:
            return "%04d-%02d-%02d" % (int(m[0]), int(m[1]), int(m[2]))
        except ValueError:
            return ""
    return ""


def kind_of(name):
    m = NAME_RE.search(name or "")
    if not m:
        return ""
    k = re.sub(r"[\s·ㆍ‧・.,]", "", m.group(1))
    return {"도시군계획": "도시·군계획"}.get(k, k)


# ---------- 접속 ----------
def api_get(sess, url, params):
    """API 한 건 요청. 일시 오류는 4번까지 다시 시도한다. 오류 문구에서 인증키는 가린다."""
    last = None
    for i in range(4):
        try:
            r = sess.get(url, params=params, timeout=(10, 60), verify=getattr(sess, "ca_verify", True))
            r.raise_for_status()
            return r
        except requests.RequestException as e:
            last = mask(e)
            print(f"    요청 실패({i + 1}/4): {last}", file=sys.stderr)
            if fm.is_reset(e) and i >= 1:
                sess.close()
                fm.use_tls12(sess)
            time.sleep(2 * (i + 1))
    raise ApiError(f"접속하지 못했습니다: {last}")


def api_json(sess, url, params):
    r = api_get(sess, url, dict(params, OC=OC, type="JSON"))
    text = r.content.decode("utf-8", errors="replace")
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        snippet = re.sub(r"\s+", " ", BeautifulSoup(text, "html.parser").get_text(" "))[:300]
        if re.search(r"검증|인증|미신청|IP|도메인|권한|OC", snippet):
            raise ApiError("인증키(OC) 또는 접속 주소 확인에 실패했습니다: " + mask(snippet))
        raise ApiError("JSON 이 아닌 내용을 받았습니다: " + mask(snippet))


def find_key(obj, key):
    """중첩된 JSON 안에서 처음 나오는 key 의 값을 찾는다."""
    if isinstance(obj, dict):
        if key in obj:
            return obj[key]
        for v in obj.values():
            r = find_key(v, key)
            if r is not None:
                return r
    elif isinstance(obj, list):
        for v in obj:
            r = find_key(v, key)
            if r is not None:
                return r
    return None


def walk_dicts(obj):
    """중첩된 JSON 의 모든 dict 를 문서 순서대로 돌려준다."""
    if isinstance(obj, dict):
        yield obj
        for v in obj.values():
            yield from walk_dicts(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from walk_dicts(v)


def as_text(v):
    if v is None:
        return ""
    if isinstance(v, list):
        return "\n".join(as_text(x) for x in v if x is not None)
    if isinstance(v, dict):
        return "\n".join(as_text(x) for x in v.values())
    s = str(v)
    if "<" in s and ">" in s:
        s = BeautifulSoup(s.replace("<br>", "\n").replace("<br/>", "\n"), "html.parser").get_text()
    return s


# ---------- 목록 ----------
def split_org(org):
    """'경기도 여주시' → ('경기도', '여주시'),  '경기도' → ('경기도', '')"""
    parts = clean(org).split(" ")
    if len(parts) == 1:
        return parts[0], ""
    return parts[0], " ".join(parts[1:])


def search_keyword(sess, kw):
    found, total, page = {}, None, 1
    while page <= MAX_PAGES:
        d = api_json(sess, SEARCH_URL, {"target": "ordin", "nw": "1", "knd": "30001", "search": "1", "query": kw,
                                        "display": str(DISPLAY), "page": str(page)})
        if total is None:
            t = find_key(d, "totalCnt")
            total = int(str(t).replace(",", "")) if t is not None and str(t).replace(",", "").isdigit() else None
        rows = []
        for dd in walk_dicts(d):
            if "자치법규명" in dd and "자치법규ID" in dd:
                rows.append(dd)
        if not rows:
            break
        for r in rows:
            name = clean(r.get("자치법규명"))
            kd = kind_of(name)
            if not kd:
                continue
            kind_type = clean(r.get("자치법규종류"))
            if kind_type and "조례" not in kind_type:
                continue
            ident = clean(r.get("자치법규ID"))
            org = clean(r.get("지자체기관명"))
            sido, sgg = split_org(org)
            found[ident] = {
                "alrNo": ident, "histNo": clean(r.get("자치법규일련번호")), "org": org, "name": name, "state": "현",
                "date": to_iso(r.get("공포일자")), "enforce": to_iso(r.get("시행일자")), "type": "조례",
                "revKind": clean(r.get("제개정구분명")), "dept": "", "kind": kd,
                "ctpv": sido, "sgg": sgg or "000",
                "link": "https://www.law.go.kr/ordinInfoP.do?ordinSeq=" + quote(clean(r.get("자치법규일련번호"))),
            }
        print(f"   '{kw}' {page}쪽: 받은 {len(rows)}건 / 누적 해당 조례 {len(found)}건")
        if total is not None and page * DISPLAY >= total:
            break
        page += 1
        time.sleep(SLEEP)
    return found


# ---------- 본문 ----------
JO_RE = re.compile(r"^\s*(제\s*\d+\s*조(?:\s*의\s*\d+)?\s*\([^)]*\)|제\s*\d+\s*조(?:\s*의\s*\d+)?)\s*(.*)$", re.S)


def parse_detail(d):
    """본문 조회 결과(JSON)를 화면용 글 덩어리로 바꾼다. 조문을 하나도 찾지 못하면 None."""
    head = {"title": "", "enforce": "", "promul": "", "dept": "", "tel": ""}
    base = None
    for dd in walk_dicts(d):
        if "자치법규명" in dd and ("시행일자" in dd or "공포일자" in dd):
            base = dd
            break
    if base:
        head["title"] = clean(base.get("자치법규명"))
        ef = to_iso(base.get("시행일자"))
        if ef:
            head["enforce"] = "[시행 " + ef.replace("-", ".") + "]"
        pd, pn = to_iso(base.get("공포일자")), clean(base.get("공포번호"))
        info = clean(base.get("제개정정보"))
        head["promul"] = " ".join(x for x in [("(" + info + ")") if info else "",
                                              pd.replace("-", ".") if pd else "",
                                              ("조례 제" + pn + "호") if pn else ""] if x)
        head["dept"] = clean(base.get("담당부서명"))
        head["tel"] = clean(base.get("전화번호"))
    blocks = []
    for dd in walk_dicts(d):
        if "조내용" in dd:
            body = as_text(dd.get("조내용")).strip()
            if not body and not clean(dd.get("조제목")):
                continue
            flag = clean(dd.get("조문여부"))
            if flag == "N":
                blocks.append({"k": "h", "t": clean(body)})
                continue
            m = JO_RE.match(body)
            blk = {"k": "p", "lv": 1, "t": body}
            if m and m.group(2) is not None and m.group(1):
                blk = {"k": "p", "lv": 1, "b": clean(m.group(1)), "t": m.group(2).strip()}
            blocks.append(blk)
    jo_count = len(blocks)
    for dd in walk_dicts(d):
        if "부칙내용" in dd:
            body = as_text(dd.get("부칙내용")).strip()
            if not body:
                continue
            title = "부칙"
            pd, pn = to_iso(dd.get("부칙공포일자")), clean(dd.get("부칙공포번호"))
            if pd or pn:
                title += " (" + " ".join(x for x in [pd.replace("-", ".") if pd else "", ("제" + pn + "호") if pn else ""] if x) + ")"
            blocks.append({"k": "s", "t": title})
            blocks.append({"k": "p", "lv": 2, "t": body})
    if jo_count == 0:
        return None
    return {"head": head, "blocks": blocks}


def fetch_detail(sess, item):
    params = {"target": "ordin"}
    if item["histNo"]:
        params["MST"] = item["histNo"]
    else:
        params["ID"] = item["alrNo"]
    return parse_detail(api_json(sess, SERVICE_URL, params))



# ---------- 별표·서식 ----------
BYL_FILE = OUT_DIR / "_byl.json"


def safe_link(link):
    """링크에서 인증키(OC)를 빼고 절대 주소로 바꾼다."""
    link = clean(link)
    if not link:
        return ""
    link = re.sub(r"([?&])OC=[^&]*&?", r"\1", link).rstrip("?&")
    if link.startswith("/"):
        link = BASE + link
    return link


def api_json_patient(sess, url, params, tries=4):
    """법제처가 잠깐 느릴 때를 위해, 한 쪽을 못 받으면 1분씩 쉬었다가 다시 시도한다(최대 tries번)."""
    for k in range(tries):
        try:
            return api_json(sess, url, params)
        except ApiError as e:
            if k == tries - 1 or "접속하지 못했습니다" not in str(e):
                raise
            print(f"    별표 목록 {params.get('page')}쪽을 못 받아 {60 * (k + 1)}초 쉬었다가 다시 시도합니다. ({k + 1}/{tries - 1})", file=sys.stderr)
            time.sleep(60 * (k + 1))


def collect_byl(sess, items):
    """조례별 별표·서식 목록을 모은다. (파일 링크만. 실패해도 본문 수집에는 영향이 없다)"""
    want = {it["histNo"]: it["alrNo"] for it in items if it["histNo"]}
    byl, seen_rows, probe = {}, 0, None
    for kw in KEYWORDS:
        page, total = 1, None
        while page <= MAX_PAGES:
            d = api_json_patient(sess, SEARCH_URL, {"target": "ordinbyl", "search": "2", "query": kw,
                                            "display": str(DISPLAY), "page": str(page)})
            if total is None:
                t = find_key(d, "totalCnt")
                total = int(str(t).replace(",", "")) if t is not None and str(t).replace(",", "").isdigit() else None
            rows = [dd for dd in walk_dicts(d) if "별표명" in dd and "관련자치법규일련번호" in dd]
            if not rows and total is not None and page * DISPLAY < total:      # 중간 쪽이 비어서 오면 멈추지 말고 한 번 더 요청한다
                time.sleep(SLEEP * 3)
                d = api_json_patient(sess, SEARCH_URL, {"target": "ordinbyl", "search": "2", "query": kw,
                                                "display": str(DISPLAY), "page": str(page)})
                rows = [dd for dd in walk_dicts(d) if "별표명" in dd and "관련자치법규일련번호" in dd]
                if not rows:
                    print(f"::warning title=별표 목록 일부 누락::'{kw}' {page}쪽이 비어 있어 건너뜁니다. 다음 수집 때 다시 확인합니다.")
                    page += 1
                    continue
            if not rows:
                break
            for r in rows:
                seen_rows += 1
                alr = want.get(clean(r.get("관련자치법규일련번호")))
                if not alr:
                    continue
                if probe is None:
                    probe = r
                ent = {"id": clean(r.get("별표일련번호")), "no": clean(r.get("별표번호")), "name": clean(r.get("별표명")), "kind": clean(r.get("별표종류")),
                       "file": safe_link(r.get("별표서식파일링크"))}
                lst = byl.setdefault(alr, [])
                if ent not in lst:
                    lst.append(ent)
            if total is not None and page * DISPLAY >= total:
                break
            page += 1
            time.sleep(SLEEP)
    print(f"별표·서식: 조회 {seen_rows}건 중 대상 조례 {len(byl)}곳 / {sum(len(v) for v in byl.values())}건")
    if probe:
        print("   별표 항목 예시(확인용): " + mask(json.dumps({k: str(v)[:60] for k, v in list(probe.items())[:14]}, ensure_ascii=False)))
        link = clean(probe.get("별표서식파일링크"))
        if link:
            try:
                r = api_get(sess, safe_link(link) if not link.startswith("http") else safe_link(link), {})
                print(f"   별표 파일 확인: 형식 {r.headers.get('Content-Type', '?')} / {len(r.content)}바이트 / "
                      f"파일명 {r.headers.get('Content-Disposition', '-')[:80]}")
            except Exception as e:
                print(f"   별표 파일 확인 실패: {mask(e)}", file=sys.stderr)
    for lst in byl.values():
        lst.sort(key=lambda x: (int(re.sub(r"\D", "", x["no"]) or 0), x["name"]))
    write_json(BYL_FILE, byl)
    return byl


SOLAR_DIR = OUT_DIR / "solar"
SV = 2                                   # 분석 방식을 바꾸면 올려서 전체를 다시 분석한다
FORM_RE = re.compile(r"별지|제\s*\d+\s*호\s*서식|신청서|서약서|동의서|위임장|확인서|심의조서")
MAX_TRIES = 3
PICV = 1                                      # 별표 그림(도식)을 꺼내는 기능의 버전(올리면 그림이 있을 수 있는 별표를 한 번 더 읽는다)
IMG_DIR = SOLAR_DIR.parent / "img"


def _solar_path(alr):
    return SOLAR_DIR / f"{alr}.json"


def _load_solar(alr):
    try:
        return json.loads(_solar_path(alr).read_text(encoding="utf-8"))
    except Exception:
        return None


def mark_solar(items):
    """저장된 분석 결과를 보고 목록(index.json)에 '태양광 규정 있음(1)/없음(0)' 표시를 붙인다. (분석 전이면 표시 없음)"""
    for it in items:
        sol = _load_solar(it["alrNo"])
        if sol:
            it["solar"] = 1 if (sol.get("law") or any(r.get("groups") for r in sol.get("byl", []))) else 0


def save_pics(alr, bid, data):
    """별표 파일 안의 관련 그림을 data/ordin/img/<조례>/ 에 저장하고, 화면이 쓸 목록 [{f, cap}] 을 돌려준다."""
    pics, skipped = solar.file_pics(data)
    out = []
    if pics:
        d = IMG_DIR / str(alr)
        d.mkdir(parents=True, exist_ok=True)
        for n, p in enumerate(pics, 1):
            name = f"{re.sub(r'[^0-9A-Za-z]', '', str(bid))}_{n}.{p['ext']}"
            (d / name).write_bytes(p["bytes"])
            out.append({"f": f"img/{alr}/{name}", "cap": p["cap"]})
    return out, skipped


def prune_pics(alr, keep_files):
    """그 조례의 그림 폴더에서, 지금 분석 결과가 쓰지 않는 파일(개정으로 사라진 그림)을 지운다."""
    d = IMG_DIR / str(alr)
    if not d.is_dir():
        return
    for f in d.iterdir():
        if f.is_file() and f"img/{alr}/{f.name}" not in keep_files:
            f.unlink()
    try:
        d.rmdir()
    except OSError:
        pass


def build_solar(sess, items, byl):
    """조례마다 본문·별표에서 '태양광 설치기준' 관련 조·항·호를 원문 그대로 뽑아 data/ordin/solar/<조례>.json 에 둔다.
    별표 파일은 글자만 뽑고 바로 버린다(저장하지 않음). 조례가 개정되면(histNo가 바뀌면) 새로 분석하고, 사라진 조례의 자료는 지운다."""
    SOLAR_DIR.mkdir(parents=True, exist_ok=True)
    budget = MAX_SOLAR_FILES
    done = pending = failed_files = 0
    stop = False
    streak = 0
    pauses = 0
    def _prio(it):
        # 최근 개정된 조례 중 아직 제대로 분석되지 않은 것을 먼저 처리한다(개정 직후에는 별표 목록이 늦게 채워져 문제가 잦고,
        # 시도·도 순서대로만 처리하면 뒤쪽 지역이 번번이 밀린다)
        o = _load_solar(it["alrNo"])
        stale = not (o and o.get("v") == SV and o.get("histNo") == it["histNo"]) or (o and "refMiss" not in o and o.get("bylTotal", 0) == 0)
        ymd = re.sub(r"\D", "", str(it.get("enforce") or ""))[:8]
        recent = bool(ymd) and ymd >= (datetime.now(timezone.utc) - timedelta(days=150)).strftime("%Y%m%d")
        return 0 if (stale and recent) else 1
    items = sorted(items, key=_prio)
    for it in items:
        alr = it["alrNo"]
        old = _load_solar(alr)
        fresh = old and old.get("v") == SV and old.get("histNo") == it["histNo"]
        if fresh and "refMiss" not in old and old.get("bylTotal", 0) == 0:
            fresh = False                   # 별표 0건으로 저장된 이전 기록은 한 번 더 확인한다(본문이 가리키는 별표 확인용)
        if fresh and old.get("bylTotal", 0) != len(byl.get(alr, [])):
            fresh = False                   # 별표 목록이 달라졌다(개정 직후 법제처 목록이 늦게 채워진 경우 등) → 다시 분석
        if fresh and old.get("refMiss"):
            fresh = False                   # 본문이 가리키는 별표가 법제처 목록에 아직 없었다(개정 직후 등) → 다음 수집 때 다시 확인
        if fresh and any(b.get("ok") and (b.get("groups") or b.get("ref")) and b.get("pv") != PICV for b in old.get("byl", [])):
            fresh = False                   # 그림(도식) 꺼내기가 생기기 전에 읽은 별표는 한 번 더 읽는다
        if fresh and old.get("lawv") == solar.LAWV and not (old.get("unread") and old.get("tries", 1) < MAX_TRIES):
            continue
        try:
            body = json.loads((OUT_DIR / f"{alr}.json").read_text(encoding="utf-8"))
        except Exception:
            pending += 1                    # 본문을 아직 못 읽었으면 다음 수집 때 함께 분석한다
            continue
        law = solar.law_groups(body.get("blocks", []))
        refs = solar.ref_nums(law)                          # 본문이 '별표 N'을 태양광 설치 기준으로 가리키면 그 별표는 전체를 가져온다
        entries = [e for e in byl.get(alr, []) if e.get("file") and not FORM_RE.search(e.get("name") or "")]

        def isref(e):
            ks = solar.byl_keys(e.get("name"), e.get("no"))
            return bool(refs) and ("*" in ks or bool(ks & refs))
        prev = {e.get("id"): e for e in (old or {}).get("byl", [])} if (old and old.get("v") == SV and old.get("histNo") == it["histNo"]) else {}
        def reusable(pe, e):
            return bool(pe and pe.get("ok") and bool(pe.get("ref")) == isref(e) and (pe.get("pv") == PICV or not (pe.get("groups") or pe.get("ref"))))
        need = [e for e in entries if not reusable(prev.get(e.get("id")), e)]
        if stop or len(need) > budget:
            pending += 1
            continue
        rows, unread = [], []
        for e in entries:
            pe = prev.get(e.get("id"))
            if reusable(pe, e):
                rows.append(pe)
                continue
            row = {"id": e.get("id"), "name": e.get("name") or "", "file": e.get("file"), "ok": False, "groups": [], "ref": isref(e)}
            try:
                r = api_get(sess, e["file"], {})
                budget -= 1
                data = r.content
                if len(data) > MAX_SOLAR_BYTES:
                    raise ValueError("파일이 너무 큽니다")
                whole = isref(e) and bool(solar.ANCHOR.search(e.get("name") or ""))      # 태양광·발전시설 전용 별표면 전체, 여러 시설이 섞인 별표면 태양광 부분만
                groups, _n = solar.file_groups(data, whole=whole)
                if isref(e) and not groups and not whole:                                  # 본문이 지정했는데 키워드로 못 찾으면 전체를 가져온다
                    groups, _n = solar.file_groups(data, whole=True)
                row["groups"], row["ok"] = groups, True
                if groups or isref(e):
                    row["pics"], row["picSkip"] = save_pics(alr, e.get("id"), data)      # 이격거리 산정 도식 같은 그림
                    row["pv"] = PICV
                streak = 0
            except ApiError as ex:
                budget -= 1
                streak += 1
                failed_files += 1
                print(f"    별표 파일 받기 실패({e.get('id')}): {mask(ex)}", file=sys.stderr)
                if streak >= 5:
                    if pauses < 4:          # 법제처 파일 서버가 잠깐 느려진 경우가 많다 → 3분 쉬었다가 이어서 시도한다
                        pauses += 1
                        print(f"별표 파일 받기가 연속 실패해 3분 쉬었다가 다시 시도합니다. ({pauses}/4)", file=sys.stderr)
                        time.sleep(180)
                        streak = 0
                    else:
                        print("별표 파일 받기가 계속 실패해 이번에는 여기서 멈춥니다. 다음 수집 때 이어서 분석합니다.", file=sys.stderr)
                        stop = True
            except Exception as ex:         # 한글 문서가 아니거나 읽을 수 없는 형식
                failed_files += 1
                row["ok"] = False
                row["why"] = str(ex)[:80]
            if not row["ok"]:
                unread.append(row["name"])
            rows.append(row)
            time.sleep(SLEEP * 0.5)
            if stop:
                break
        if stop and any(not r.get("ok") and not r.get("why") for r in rows):
            pending += 1
            continue
        tries = (old.get("tries", 0) + 1) if (old and fresh and old.get("unread") and any(not (prev.get(e.get("id")) or {}).get("ok") for e in entries)) else (old.get("tries", 1) if (old and fresh) else 1)
        out = {"v": SV, "lawv": solar.LAWV, "alrNo": alr, "histNo": it["histNo"], "readAt": time.strftime("%Y-%m-%d %H:%M"),
               "law": law,
               "byl": [{"id": r["id"], "name": r["name"], "file": r["file"], "ok": r["ok"], "why": r.get("why"),
                        "ref": bool(r.get("ref")), "groups": r["groups"],
                        "pics": r.get("pics") or [], "picSkip": r.get("picSkip") or 0, "pv": r.get("pv")} for r in rows],
               "refMiss": bool(refs) and not any(isref(e) for e in entries),
               "refNums": sorted(refs, key=lambda x: (len(x), x)),
               "bylTotal": len(byl.get(alr, [])), "skipped": len(byl.get(alr, [])) - len(entries),
               "unread": unread, "tries": tries}
        write_json(_solar_path(alr), out)
        prune_pics(alr, {p["f"] for r in out["byl"] for p in r["pics"]})      # 개정으로 사라진 그림 파일은 지운다
        done += 1
    keep = {it["alrNo"] for it in items}
    removed = 0
    for p in SOLAR_DIR.glob("*.json"):
        if p.stem not in keep:
            p.unlink()
            removed += 1
    if IMG_DIR.exists():
        for d in IMG_DIR.iterdir():
            if d.is_dir() and d.name not in keep:
                prune_pics(d.name, set())
    mark_solar(items)
    print(f"태양광 규정 분석: 새로 분석 {done}건, 대기 {pending}건, 읽지 못한 별표 {failed_files}건, 정리 {removed}건")



def write_json(path, obj):
    tmp = path.with_suffix(".tmp")
    # 글자 변환이 안 되는 조각이 하나 섞여 있어도 전체 저장이 멈추지 않도록 그 글자만 '?'로 바꿔 저장한다
    tmp.write_bytes(json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8", errors="replace"))
    tmp.replace(path)


def load_previous():
    try:
        return json.loads(INDEX.read_text(encoding="utf-8"))
    except Exception:
        return {}


def detail_ok(alr_no, hist_no):
    p = OUT_DIR / f"{alr_no}.json"
    if not p.exists():
        return False
    try:
        d = json.loads(p.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return False
    return d.get("histNo") == hist_no and d.get("v") == FORMAT


def sido_rank(name):
    for i, key in enumerate(SIDO_ORDER):
        if name.startswith(key):
            return i, name
    return len(SIDO_ORDER), name


def main():
    if not OC:
        print("::warning title=조례 수집 실패::인증키(LAW_OC)가 설정되어 있지 않습니다. README의 'Secrets 등록' 안내를 확인해 주세요.")
        sys.exit(1)
    now = datetime.now(KST)
    today = now.strftime("%Y-%m-%d")
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    prev_items = {it["alrNo"]: it for it in load_previous().get("items", [])}

    try:
        sess = fm.open_session(BASE + "/")
    except fm.SiteError as e:
        print(f"::warning title=조례 수집 실패::{mask(e)}")
        sys.exit(1)

    found = {}
    try:
        for kw in KEYWORDS:
            print(f"== 검색어 '{kw}'")
            found.update(search_keyword(sess, kw))
            time.sleep(SLEEP)
    except ApiError as e:
        print(f"::warning title=조례 수집 실패::{mask(e)}")
        print("이번에는 기존 내용을 그대로 둡니다.")
        sys.exit(1)
    if not found:
        print("::warning title=조례 수집 실패::조건에 맞는 조례를 하나도 찾지 못했습니다. 검색 방식이 맞지 않을 수 있습니다.")
        sys.exit(1)
    sample = list(found.values())[:5]
    print("지자체기관명 예시: " + " | ".join(f"{x['org']}→({x['ctpv']}/{x['sgg']})" for x in sample))

    items = []
    for it in found.values():
        o = prev_items.get(it["alrNo"])
        it["firstSeen"] = o.get("firstSeen") if o and o.get("firstSeen") else today
        if o and o.get("dept") and not it["dept"]:
            it["dept"] = o["dept"]
        items.append(it)

    todo = [it for it in items if not detail_ok(it["alrNo"], it["histNo"])][:MAX_DETAIL]
    got = bad = streak = 0
    shown = False
    for it in todo:
        try:
            d = fetch_detail(sess, it)
        except ApiError as e:
            d = None
            print(f"    본문 요청 실패 {it['name']}: {mask(e)}", file=sys.stderr)
            if "인증" in str(e):
                print(f"::warning title=조례 수집 실패::{mask(e)}")
                break
        if not d:
            bad += 1
            streak += 1
            if not shown:
                shown = True
                print("    본문 구조를 읽지 못했습니다. 응답 일부(확인용): " + mask(json.dumps(_last_raw(sess, it), ensure_ascii=False))[:800], file=sys.stderr)
            if streak >= 5:
                print("본문 읽기가 연속 실패해 이번에는 여기서 멈춥니다. 다음 수집 때 이어서 읽습니다.", file=sys.stderr)
                break
        else:
            streak = 0
            if d["head"].get("dept"):
                it["dept"] = d["head"]["dept"]
            d.update({"v": FORMAT, "alrNo": it["alrNo"], "histNo": it["histNo"], "readAt": now.strftime("%Y-%m-%d %H:%M")})
            write_json(OUT_DIR / f"{it['alrNo']}.json", d)
            got += 1
        time.sleep(SLEEP)
    pending = sum(1 for it in items if not detail_ok(it["alrNo"], it["histNo"]))
    print(f"조례 본문: 새로 읽음 {got}건, 읽지 못함 {bad}건, 남은 대기 {pending}건")

    try:
        byl = collect_byl(sess, items)
    except Exception as e:                      # 별표 수집이 실패해도 조례 본문 저장은 그대로 진행
        byl = None
        print(f"::warning title=별표 수집 실패::{mask(e)}")
    if byl is None:                             # 별표 목록을 못 받았으면 '별표 없음'으로 잘못 저장하지 않도록 이번에는 분석을 건너뛴다
        print("별표 목록을 받지 못해 이번에는 태양광 규정 분석을 건너뜁니다. 다음 수집 때 이어서 합니다.")
        mark_solar(items)
    else:
        try:
            build_solar(sess, items, byl)
        except Exception as e:
            print(f"::warning title=태양광 규정 분석 실패::{mask(e)}")

    keep = {it["alrNo"] for it in items} | {"_byl"}
    for p in OUT_DIR.glob("*.json"):
        if p.name != "index.json" and p.stem not in keep:
            p.unlink()

    for it in items:
        it["hasText"] = detail_ok(it["alrNo"], it["histNo"])
    by_sido = {}
    for it in items:
        by_sido.setdefault(it["ctpv"], set())
        if it["sgg"] != "000":
            by_sido[it["ctpv"]].add(it["sgg"])
    provinces = [{"code": s, "name": s, "sggs": [{"code": g, "name": g} for g in sorted(by_sido[s])]}
                 for s in sorted(by_sido, key=sido_rank)]
    items.sort(key=lambda x: (sido_rank(x["ctpv"]), x["sgg"], x["name"]))
    out = {
        "updated": now.strftime("%Y-%m-%d %H:%M"),
        "source": "국가법령정보센터(법제처) 공동활용 OPEN API",
        "sourceUrl": "https://www.law.go.kr",
        "keywords": KEYWORDS,
        "provinces": provinces,
        "items": items,
    }
    write_json(INDEX, out)
    print(f"완료: 시·도 {len(provinces)}곳 / 조례 {len(items)}건")


_RAW = {}


def _last_raw(sess, it):
    """본문 구조를 읽지 못했을 때 확인용으로 응답의 앞부분(키 구조)만 돌려준다."""
    try:
        params = {"target": "ordin", "MST": it["histNo"]} if it["histNo"] else {"target": "ordin", "ID": it["alrNo"]}
        d = api_json(sess, SERVICE_URL, params)

        def shape(o, depth=0):
            if isinstance(o, dict):
                return {k: shape(v, depth + 1) if depth < 3 else "…" for k, v in list(o.items())[:12]}
            if isinstance(o, list):
                return [shape(o[0], depth + 1)] if o else []
            return str(o)[:30]
        return shape(d)
    except Exception as e:
        return str(e)


if __name__ == "__main__":
    main()
