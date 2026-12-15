#!/usr/bin/env python3
"""자치법규정보시스템(ELIS)에서 전국 '도시계획 조례 / 군계획 조례'(현행)를 모아 data/ordin/ 에 저장합니다.

저장 결과
- data/ordin/index.json : 시·도 → 시·군·구 목록, 지자체별 조례 목록(조례명, 시행일, 제·개정구분 등)
- data/ordin/<조례번호>.json : 조례 본문 (장·조·항 단위로 나눈 글)

사이트의 '전체 자치법규' 검색 화면이 내부적으로 보내는 요청을 그대로 재현합니다.
- 시·도마다 '도시계획', '군계획'으로 검색(법규구분 = 조례, 현행)하고, 조례명이 '도시계획 조례' 또는 '군계획 조례'로
  끝나는 것만 고릅니다.
- 본문은 새 조례이거나 개정되어 이력 번호가 바뀐 것만 다시 읽습니다. (그래서 매일 돌려도 부담이 작습니다.)
- 일부 시·도를 읽지 못해도 이미 저장된 그 시·도의 내용은 그대로 둡니다.
"""
import json
import os
import re
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlencode

from bs4 import BeautifulSoup

sys.path.insert(0, str(Path(__file__).resolve().parent))
import fetch_minwon as fm          # 접속 방식(재시도·보안 연결·인증서 보완)을 그대로 쓴다

BASE = os.environ.get("ELIS_BASE", "https://www.elis.go.kr")
LIST_URL = BASE + "/allalr/allAlrList"
SGG_URL = BASE + "/allalr/selectSggList"
DETAIL_URL = BASE + "/allalr/selectAlrBdtOne"

KEYWORDS = [k.strip() for k in os.environ.get("KEYWORDS", "도시계획,군계획").split(",") if k.strip()]
PAGE_SIZE = int(os.environ.get("PAGE_SIZE", "100"))
MAX_PAGES = int(os.environ.get("MAX_PAGES", "10"))               # 시·도·검색어마다 안전장치
SLEEP = float(os.environ.get("SLEEP", "0.6"))
MAX_DETAIL = int(os.environ.get("MAX_DETAIL", "400"))            # 한 번에 본문을 새로 읽을 최대 조례 수
ONLY = [c.strip() for c in os.environ.get("ONLY", "").split(",") if c.strip()]   # 시험용: 특정 시·도 코드만
DATA_DIR = Path(os.environ.get("DATA_DIR", Path(__file__).resolve().parent.parent / "data"))
OUT_DIR = DATA_DIR / "ordin"
INDEX = OUT_DIR / "index.json"
FORMAT = 1                                                        # 본문 저장 형식 번호

KST = timezone(timedelta(hours=9))
# 조례명이 도시계획 / 군계획 / 도시·군계획 조례로 끝나는 것만 (위원회·시행규칙 등은 제외)
NAME_RE = re.compile(r"(도시\s*[·ㆍ‧・.,]?\s*군\s*계획|도시\s*계획|군\s*계획)\s*조례\s*$")
DTLS_RE = re.compile(r"fnSrchDtls\(\s*'([^']*)'\s*,\s*'([^']*)'")


def clean(s):
    return re.sub(r"\s+", " ", (s or "").replace("\xa0", " ")).strip()


def to_iso(text):
    m = re.findall(r"\d+", text or "")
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


# ---------- 화면 읽기 ----------
def page_tokens(html):
    soup = BeautifulSoup(html, "html.parser")
    csrf = ""
    i = soup.find("input", {"name": "_csrf"})
    if i and i.get("value"):
        csrf = i["value"]
    sidos = []
    sel = soup.find("select", {"id": "ctpvCd"})
    if sel:
        for o in sel.find_all("option"):
            v = (o.get("value") or "").strip()
            if v:
                sidos.append((v, clean(o.get_text())))
    return csrf, sidos


def chk_time():
    return "chkTime_" + datetime.now(KST).strftime("%Y%m%d%H%M%S") + "000"


def list_form(csrf, ctpv, kw, page):
    return {
        "_csrf": csrf, "curPage": str(page), "seq": "", "srchTabSe": "", "selAlrNo": "", "sortSe": "", "sortType": "",
        "alrNo": "", "histNo": "", "artclNo": "", "attlistSn": "", "menuNm": "allalr", "chkTime": chk_time(),
        "sidoGbn": "", "ctpvCd": ctpv, "sggCd": "", "ordnRuleSe": "00", "rvsnYmdSt": "", "rvsnYmdEnd": "",
        "nwYn": "1", "estrevSe": "", "jrsdDeptNm": "", "srchKwd": kw, "pageSize": str(PAGE_SIZE),
    }


def parse_list(html):
    """검색 결과 화면에서 (전체 건수, 조례 목록)을 읽는다."""
    soup = BeautifulSoup(html, "html.parser")
    total = None
    i = soup.find("input", {"id": "listCnt"}) or soup.find("input", {"name": "listCnt"})
    if i and (i.get("value") or "").strip().isdigit():
        total = int(i["value"])
    rows = []
    for tr in soup.find_all("tr"):
        a = tr.find("a", onclick=DTLS_RE)
        if not a:
            continue
        m = DTLS_RE.search(a["onclick"])
        tds = tr.find_all("td")
        if len(tds) < 6:
            continue
        tag = tr.find("span", class_="tagset")
        rows.append({
            "alrNo": m.group(1), "histNo": m.group(2),
            "org": clean(tds[0].get_text(" ")),
            "name": clean(a.get_text(" ")),
            "state": clean(tag.get_text()) if tag else "",
            "date": to_iso(tds[2].get_text()),
            "type": clean(tds[3].get_text()),
            "revKind": clean(tds[4].get_text()),
            "dept": clean(tds[5].get_text(" ")),
        })
    return total, rows


def collect_sido(sess, csrf, code):
    found = {}
    for kw in KEYWORDS:
        page, pages = 1, 1
        while page <= min(pages, MAX_PAGES):
            r = fm.request(sess, "POST", LIST_URL, data=list_form(csrf, code, kw, page),
                           headers={"Referer": LIST_URL, "Origin": BASE})
            total, rows = parse_list(fm.decode(r))
            if page == 1:
                pages = max(1, -(-(total or 0) // PAGE_SIZE))
                if total is None and not rows and "자치법규" not in r.text:
                    raise fm.SiteError("검색 결과 화면이 아닌 내용을 받았습니다.")
            for it in rows:
                if it["type"] and it["type"] != "조례":
                    continue
                kd = kind_of(it["name"])
                if kd:
                    it["kind"] = kd
                    found[it["alrNo"]] = it
            if not rows:
                break
            page += 1
            time.sleep(SLEEP)
    return list(found.values())


def get_sggs(sess, csrf, code):
    r = fm.request(sess, "POST", SGG_URL, data={"ctpvCd": code},
                   headers={"X-CSRF-TOKEN": csrf, "X-Requested-With": "XMLHttpRequest", "Referer": LIST_URL})
    out = []
    for d in r.json():
        cd, nm = str(d.get("sggCd") or "").strip(), clean(d.get("sggNm"))
        if cd and nm and nm != "전체":
            out.append({"code": cd, "name": nm})
    return out


# ---------- 본문 읽기 ----------
def _text(el):
    for br in el.find_all("br"):
        br.replace_with("\n")
    return re.sub(r"[ \t\r\f\v\xa0]+", " ", el.get_text()).replace(" \n", "\n").replace("\n ", "\n").strip()


def parse_detail(html):
    """조례 본문 화면에서 제목·공포 정보·본문 글을 읽는다. 본문을 찾지 못하면 None."""
    soup = BeautifulSoup(html, "html.parser")
    ca = soup.select_one(".policy-detail .cont-area") or soup.select_one("#bdtSrch .cont-area")
    if ca is None:
        return None
    ta = soup.select_one(".policy-detail .title-area")
    head = {"title": "", "enforce": "", "promul": "", "dept": "", "tel": ""}
    if ta:
        t = ta.find("strong", class_="tit")
        head["title"] = clean(t.get_text()) if t else ""
        p = ta.find("p", class_="txt")
        if p:
            lines = [clean(x) for x in _text(p).split("\n") if clean(x)]
            if lines:
                head["enforce"] = lines[0]
            if len(lines) > 1:
                head["promul"] = lines[1]
        for ln in _text(ta).split("\n"):
            if "관리책임부서명" in ln:
                head["dept"] = clean(ln.split(":", 1)[-1])
            if "관리책임전화번호" in ln:
                head["tel"] = clean(ln.split(":", 1)[-1])
    blocks = []
    for box in ca.find_all("div", recursive=False):
        for ch in box.find_all(["p", "span", "ul", "div"], recursive=False):
            if ch.name == "p":
                cls = " ".join(ch.get("class") or [])
                strong = ch.find("strong")
                if strong and "color-jang" in " ".join(strong.get("class") or []):
                    blocks.append({"k": "h", "t": clean(strong.get_text())})
                    continue
                lv = 1 if "p-01" in cls else 3 if "p-03" in cls else 2
                b = ""
                if strong and "color-jo" in " ".join(strong.get("class") or []):
                    b = clean(strong.get_text())
                    strong.extract()
                for tag in ch.select("span.color-revtag"):
                    tag.replace_with(" " + clean(tag.get_text()) + " ")
                body = _text(ch)
                if b or body:
                    blk = {"k": "p", "lv": lv, "t": body}
                    if b:
                        blk["b"] = b
                    blocks.append(blk)
            elif ch.name == "span":
                t = clean(ch.get_text())
                if t:
                    blocks.append({"k": "s", "t": t})
            elif ch.name == "ul":
                for li in ch.find_all("li"):
                    t = clean(li.get_text())
                    if t:
                        blocks.append({"k": "p", "lv": 2, "t": "· (첨부) " + t})
            elif ch.name == "div":
                st = ch.find("strong")
                if st:
                    blocks.append({"k": "s", "t": clean(st.get_text())})
                for li in ch.find_all("li"):
                    t = clean(li.get_text())
                    if t:
                        blocks.append({"k": "p", "lv": 2, "t": "· (첨부) " + t})
    if not blocks:
        return None
    return {"head": head, "blocks": blocks}


def fetch_detail(sess, alr_no, hist_no, ctpv):
    params = {"alrNo": alr_no, "histNo": hist_no, "menuNm": "allalr", "nwYn": "1", "ctpvCd": ctpv}
    r = fm.request(sess, "GET", DETAIL_URL + "?" + urlencode(params), headers={"Referer": LIST_URL})
    return parse_detail(fm.decode(r))


# ---------- 저장 ----------
def load_previous():
    if INDEX.exists():
        try:
            return json.loads(INDEX.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            print("기존 index.json 을 읽지 못해 새로 시작합니다.", file=sys.stderr)
    return {}


def write_json(path, obj):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    tmp.replace(path)


def detail_ok(alr_no, hist_no):
    p = OUT_DIR / f"{alr_no}.json"
    if not p.exists():
        return False
    try:
        d = json.loads(p.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return False
    return d.get("histNo") == hist_no and d.get("v") == FORMAT


def main():
    now = datetime.now(KST)
    today = now.strftime("%Y-%m-%d")
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    prev = load_previous()
    prev_prov = {p["code"]: p for p in prev.get("provinces", [])}
    prev_items = {it["alrNo"]: it for it in prev.get("items", [])}

    try:
        sess = fm.open_session(LIST_URL)
        html = fm.decode(fm.request(sess, "GET", LIST_URL))
    except fm.SiteError as e:
        print(f"::warning title=조례 수집 실패::{e}")
        print("사이트에 접속하지 못해 이번에는 기존 내용을 그대로 둡니다.")
        sys.exit(1)
    csrf, sidos = page_tokens(html)
    if not sidos:
        print("::warning title=조례 수집 실패::시·도 선택 목록을 찾지 못했습니다. 사이트 화면이 바뀌었을 수 있습니다.")
        sys.exit(1)
    if ONLY:
        sidos = [s for s in sidos if s[0] in ONLY]

    provinces, new_items, ok_sidos, failed = [], {}, set(), []
    for code, name in sidos:
        print(f"== {name}")
        old = prev_prov.get(code, {})
        entry = {"code": code, "name": name, "sggs": old.get("sggs", [])}
        try:
            entry["sggs"] = get_sggs(sess, csrf, code) or entry["sggs"]
        except Exception as e:                     # 시·군·구 목록을 못 읽어도 조례 수집은 계속
            print(f"    시·군·구 목록을 읽지 못했습니다: {e}", file=sys.stderr)
        try:
            items = collect_sido(sess, csrf, code)
        except Exception as e:
            failed.append(name)
            print(f"::warning title={name} 수집 실패::{e}")
            for it in prev_items.values():          # 이 시·도는 이전 내용을 그대로 둔다
                if it["alrNo"][:2] == code:
                    new_items[it["alrNo"]] = it
            provinces.append(entry)
            continue
        ok_sidos.add(code)
        print(f"   도시계획·군계획 조례 {len(items)}건")
        for it in items:
            o = prev_items.get(it["alrNo"])
            it["firstSeen"] = o.get("firstSeen") if o and o.get("firstSeen") else today
            it["ctpv"], it["sgg"] = it["alrNo"][:2], it["alrNo"][2:5]
            new_items[it["alrNo"]] = it
        provinces.append(entry)
        time.sleep(SLEEP)

    # 본문: 새 조례이거나 개정되어 이력 번호가 바뀐 것만 읽는다
    todo = [it for it in new_items.values() if not detail_ok(it["alrNo"], it["histNo"])][:MAX_DETAIL]
    got = bad = streak = 0
    for it in todo:
        try:
            d = fetch_detail(sess, it["alrNo"], it["histNo"], it["ctpv"])
        except Exception as e:
            d = None
            print(f"    본문 요청 실패 {it['name']}: {e}", file=sys.stderr)
        if not d:
            bad += 1
            streak += 1
            if streak >= 5:
                print("본문 읽기가 연속 실패해 이번에는 여기서 멈춥니다. 다음 수집 때 이어서 읽습니다.", file=sys.stderr)
                break
        else:
            streak = 0
            d.update({"v": FORMAT, "alrNo": it["alrNo"], "histNo": it["histNo"], "readAt": now.strftime("%Y-%m-%d %H:%M")})
            write_json(OUT_DIR / f"{it['alrNo']}.json", d)
            got += 1
        time.sleep(SLEEP)
    pending = sum(1 for it in new_items.values() if not detail_ok(it["alrNo"], it["histNo"]))
    print(f"조례 본문: 새로 읽음 {got}건, 읽지 못함 {bad}건, 남은 대기 {pending}건")

    # 더 이상 목록에 없는 조례의 본문 파일 정리 (정상 수집한 시·도만)
    for p in OUT_DIR.glob("*.json"):
        if p.name == "index.json":
            continue
        if p.stem not in new_items and p.stem[:2] in ok_sidos:
            p.unlink()

    if not ok_sidos and prev.get("items"):
        print("모든 시·도 수집에 실패해 기존 내용을 그대로 둡니다.")
        sys.exit(1)

    for it in new_items.values():
        it["hasText"] = detail_ok(it["alrNo"], it["histNo"])
    items = sorted(new_items.values(), key=lambda x: (x["ctpv"], x["sgg"], x["name"]))
    out = {
        "updated": now.strftime("%Y-%m-%d %H:%M"),
        "source": "자치법규정보시스템(ELIS)",
        "sourceUrl": BASE + "/allalr/allAlrList",
        "keywords": KEYWORDS,
        "provinces": provinces,
        "items": items,
    }
    write_json(INDEX, out)
    print(f"완료: 시·도 성공 {len(ok_sidos)}곳" + (f" / 실패 {len(failed)}곳({', '.join(failed)})" if failed else "")
          + f" / 조례 {len(items)}건")


if __name__ == "__main__":
    main()
