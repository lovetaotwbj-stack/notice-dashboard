#!/usr/bin/env python3
"""별표 진단 (원인 파악용): 지정한 지자체 조례의 별표를 하나씩 따라가며 어디서 막히는지 보여 줍니다.

  1) 법제처가 알려 주는 별표 목록(이름, 파일 링크가 있는지)
  2) 파일을 실제로 받아 보기 (형식, 크기)
  3) 글자 뽑기와 '태양광·발전시설' 찾기
  4) 지금 저장소에 저장돼 있는 분석 결과(data/ordin/solar)

아무것도 저장하지 않고 화면(로그)에만 보여 줍니다. 인증키는 나오지 않습니다.
환경 변수 NAMES 에 지자체 이름을 쉼표로 적습니다. 예) 예산군,태안군
"""
import json
import os
import re
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import fetch_ordin as fo
import solar

fm = fo.fm


def kind_of_bytes(b):
    if b[:8] == b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1":
        return "hwp(구형 한글)"
    if b[:4] == b"PK\x03\x04":
        return "zip 계열(hwpx 또는 docx 등)"
    if b[:4] == b"%PDF":
        return "PDF"
    if b[:5].lower() in (b"<html", b"<!doc") or b[:1] == b"<":
        return "웹 문서(HTML)·오류 화면일 수 있음"
    return "알 수 없음(앞 8바이트 " + b[:8].hex() + ")"


def main():
    if not fo.OC:
        print("인증키(LAW_OC)가 없습니다.")
        sys.exit(1)
    names = [n.strip() for n in os.environ.get("NAMES", "").split(",") if n.strip()]
    if not names:
        print("NAMES 가 비어 있습니다.")
        sys.exit(1)
    items = fo.load_previous().get("items", [])
    targets = [it for it in items if any(n in (it.get("org") or "") or n in (it.get("name") or "") for n in names)]
    print(f"대상 조례 {len(targets)}건: " + " | ".join(f"{t['org']} {t['name']}" for t in targets))
    if not targets:
        print("저장된 조례 목록에서 찾지 못했습니다. 지자체 이름을 확인해 주세요.")
        return
    want = {t["histNo"]: t for t in targets if t.get("histNo")}

    rows = {}                                   # histNo -> [별표 원본 행]
    try:
        sess = fm.open_session(fo.BASE + "/")
    except Exception as e:
        sess = None
        print("※ 법제처에 접속하지 못해 별표 목록·파일 확인은 건너뛰고, 저장소에 저장된 분석 결과만 보여 줍니다.")
    for kw in (fo.KEYWORDS if sess else []):
        page, total = 1, None
        while page <= fo.MAX_PAGES:
            d = fo.api_json(sess, fo.SEARCH_URL, {"target": "ordinbyl", "search": "2", "query": kw,
                                                  "display": str(fo.DISPLAY), "page": str(page)})
            if total is None:
                t = fo.find_key(d, "totalCnt")
                total = int(str(t).replace(",", "")) if t is not None and str(t).replace(",", "").isdigit() else None
            rs = [dd for dd in fo.walk_dicts(d) if "별표명" in dd and "관련자치법규일련번호" in dd]
            if not rs:
                break
            for r in rs:
                h = fo.clean(r.get("관련자치법규일련번호"))
                if h in want:
                    lst = rows.setdefault(h, [])
                    if r not in lst:
                        lst.append(r)
            if total is not None and page * fo.DISPLAY >= total:
                break
            page += 1
            time.sleep(fo.SLEEP)
        print(f"[별표 목록 조회] 검색어 '{kw}' 끝 ({page}쪽까지)")

    for h, t in want.items():
        print("\n" + "=" * 70)
        print(f"■ {t['org']} {t['name']} (일련번호 {h}, 시행 {t.get('enforce')})")
        lst = rows.get(h, [])
        if sess is not None and not lst:
            print("  ▶ 법제처 별표 목록에 이 조례의 별표가 하나도 없습니다. (별표 수집 단계에서 빠짐)")
        for r in lst:
            nm = fo.clean(r.get("별표명"))
            print(f"\n  ▶ 별표 {fo.clean(r.get('별표번호'))} | {nm} | 종류 {fo.clean(r.get('별표종류'))}")
            for k, v in r.items():
                if "링크" in k or "파일" in k:
                    print(f"      항목 '{k}': " + (fo.mask(fo.safe_link(v))[:110] if fo.clean(v) else "(비어 있음)"))
            if fo.FORM_RE.search(nm):
                print("      → 서식·신청서 이름이라 분석에서 제외됩니다.")
                continue
            link = fo.safe_link(r.get("별표서식파일링크"))
            if not link:
                print("      → 파일 링크가 비어 있어 읽을 수 없습니다.")
                continue
            try:
                resp = fo.api_get(sess, link, {})
            except Exception as e:
                print(f"      → 파일 받기 실패: {fo.mask(e)}")
                continue
            data = resp.content
            print(f"      파일: {len(data):,}바이트 / 형식 {kind_of_bytes(data)} / 서버 표시 {resp.headers.get('Content-Type', '?')}")
            try:
                lines = solar.file_lines(data)
            except Exception as e:
                print(f"      → 글자 뽑기 실패: {fo.mask(e)}")
                continue
            hits = [i for i, l in enumerate(lines) if solar.ANCHOR.search(l)]
            print(f"      글자 줄 {len(lines)}개 / '태양광·발전시설' 들어간 줄 {len(hits)}개")
            for i in hits[:4]:
                print(f"        [{i}] {lines[i][:90]}")
            groups, _n = solar.file_groups(data)
            print(f"      태양광 관련 묶음 {len(groups)}개" + ("" if groups else "  ← 비어 있음"))

        sp = fo.SOLAR_DIR / f"{t['alrNo']}.json"
        print("\n  ▶ 저장소에 저장된 분석 결과")
        if not sp.exists():
            print("      없음 (아직 분석되지 않았습니다)")
            continue
        try:
            s = json.loads(sp.read_text(encoding="utf-8"))
        except Exception as e:
            print(f"      읽기 실패: {e}")
            continue
        print(f"      분석 방식 v{s.get('v')} (현재 v{fo.SV}) / 분석 {s.get('readAt')} / 저장된 일련번호 {s.get('histNo')} "
              f"{'(현재와 같음)' if s.get('histNo') == t.get('histNo') else '(현재와 다름!)'}")
        print(f"      별표 전체 {s.get('bylTotal')}건 중 제외 {s.get('skipped')}건 / 읽지 못함 {s.get('unread')} / 시도 {s.get('tries')}회")
        print(f"      조례 본문에서 찾은 조문 {len(s.get('law') or [])}개 / 본문이 가리키는 별표를 못 찾음(재확인 대기): {s.get('refMiss')}")
        for b in s.get("byl", []):
            print(f"        - {b.get('name')}: {'읽음' if b.get('ok') else '못 읽음 ' + str(b.get('why') or '')}{' [본문 지정]' if b.get('ref') else ''}, 태양광 묶음 {len(b.get('groups') or [])}개")


if __name__ == "__main__":
    main()
