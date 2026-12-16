#!/usr/bin/env python3
"""전국 조례의 태양광 분석 결과(data/ordin/solar/*.json)를 한꺼번에 훑어서
‘풍력 등 다른 발전 기준이 태양광 요약에 섞였을 가능성이 있는 곳’을 찾아 audit.txt 로 만든다.
(아무것도 저장·수정하지 않고, 읽기만 합니다)"""
import json, re, pathlib

ROOT = pathlib.Path("data/ordin")
NONSOL = re.compile(r"풍력|풍차|풍황|풍속|블레이드|터빈|정온\s*시설|수력|조력|지열|연료전지|바이오|화력|원자력|열병합")
DIST = re.compile(r"\d[\d,]*(?:\.\d+)?\s*(?:미터|킬로미터|m|㎞|km)")

try:
    items = json.loads((ROOT / "index.json").read_text(encoding="utf-8")).get("items", [])
except Exception:
    items = []
names = {str(i.get("alrNo")): i.get("name", "") for i in items}

out, flagged, total = [], 0, 0
for p in sorted((ROOT / "solar").glob("*.json")):
    try:
        d = json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        continue
    total += 1
    blocks = []
    for a in d.get("law", []) or []:
        for g in a.get("groups", []) or []:
            blocks.append(("본문 " + str(a.get("ref", ""))[:30], g.get("lines", [])))
    for b in d.get("byl", []) or []:
        for g in b.get("groups", []) or []:
            blocks.append(("별표 " + str(b.get("name", ""))[:30], g.get("lines", [])))
    hits = []
    for src, lines in blocks:
        if not any(NONSOL.search(l) for l in lines):
            continue
        for l in lines:
            if DIST.search(l) and not re.search(r"태양\s*광", l):
                hits.append((src, l))
    if hits:
        flagged += 1
        out.append("■ %s (%s)" % (names.get(p.stem, p.stem), p.stem))
        for src, l in hits[:6]:
            out.append("   [%s] %s" % (src, re.sub(r"\s+", " ", l)[:230]))
        out.append("")

head = "점검한 조례 %d건 중 ‘풍력 등과 같은 묶음에 있으면서 태양광 말이 없는 거리 기준’이 있는 조례 %d건\n" % (total, flagged)
text = head + "\n" + "\n".join(out)
pathlib.Path("audit.txt").write_text(text, encoding="utf-8")
print(text[:6000])
