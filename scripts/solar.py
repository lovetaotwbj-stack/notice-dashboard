"""조례 본문과 별표(hwp·hwpx)에서 '태양광 설치기준'과 관련된 조·항·호를 원문 그대로 뽑아 내는 도구.

- 요약하지 않습니다. 글 속에 태양광 관련 말이 들어 있는 부분(과 그 아래 세부 항목)만 그대로 가져옵니다.
- 별표 파일은 글자만 뽑고 파일은 저장하지 않습니다. (저장소 용량을 쓰지 않기 위해서입니다)
"""
import io
import re
import struct
import zlib
import zipfile
import xml.etree.ElementTree as ET

# ① 1차 키워드: 이 말이 들어 있는 조문(별표는 해당 항목)만 '태양광 관련 규정'으로 봅니다.
LAWV = 3                                 # 조례 본문 발췌 방식 버전 (바꾸면 본문 쪽만 다시 만든다. 별표 파일은 다시 받지 않는다)
ANCHOR = re.compile(r"태양광|발전\s*시설")
# ② 함께 보여 줄 만한 말: ①이 있는 규정 안에서만 눈에 띄게 표시합니다.
EXTRA = re.compile(r"이격\s*거리|경사도|주거\s*밀집\s*지역|자연\s*취락\s*지구|관광")
HILITE = re.compile(ANCHOR.pattern + "|" + EXTRA.pattern)

# 줄 앞의 번호 모양으로 '항·호·목'의 깊이를 가늠합니다. 숫자가 작을수록 큰 항목입니다.
LEVELS = [
    (re.compile(r"^[①-⑳㉑-㉟]"), 1),
    (re.compile(r"^\d+(?:\s*의\s*\d+)?\s*\.(?!\d)"), 2),
    (re.compile(r"^[가-힣]\s*\."), 3),
    (re.compile(r"^\d+(?:\s*의\s*\d+)?\s*\)"), 4),
    (re.compile(r"^[가-힣]\s*\)"), 5),
    (re.compile(r"^\(\s*\d+\s*\)"), 6),
    (re.compile(r"^\(\s*[가-힣]\s*\)"), 7),
    (re.compile(r"^[㉠-㉻]"), 8),
]
MAX_GROUP_LINES = 45
MAX_GROUP_CHARS = 3500
MAX_TOTAL_CHARS = 24000


def level_of(line):
    s = line.strip()
    for rx, lv in LEVELS:
        if rx.match(s):
            return lv
    return None


# ---------------------------------------------------------------- 글자 뽑기
_EXT = set([1, 2, 3, 4, 5, 6, 7, 8, 9, 11, 12, 14, 15, 16, 17, 18, 19, 20, 21, 22, 23])


def _hwp_para_text(rec):
    out = []
    i, n = 0, len(rec) // 2 * 2
    while i < n:
        ch = rec[i] | (rec[i + 1] << 8)
        if 0xD800 <= ch < 0xDC00 and i + 3 < len(rec) + 0 and 0xDC00 <= (rec[i + 2] | (rec[i + 3] << 8)) < 0xE000:
            lo = rec[i + 2] | (rec[i + 3] << 8)      # 드물게 쓰는 한자 등은 두 칸(서로게이트 쌍)으로 저장되어 있다
            out.append(chr(0x10000 + ((ch - 0xD800) << 10) + (lo - 0xDC00)))
            i += 4
            continue
        if 0xD800 <= ch < 0xE000:                    # 짝이 맞지 않는 조각은 버린다 (저장할 때 오류가 나지 않도록)
            i += 2
            continue
        if ch >= 32:
            out.append(chr(ch))
            i += 2
            continue
        if ch in _EXT:                      # 표·그림·탭 같은 자리 표시는 16바이트
            if ch == 9:
                out.append(" ")
            i += 16
            continue
        if ch == 10:
            out.append("\n")
        elif ch in (24, 30, 31):
            out.append("-" if ch == 24 else " ")
        i += 2
    return "".join(out)


# ---------------------------------------------------------------- 표 읽기
# 표 칸의 글자를 줄줄이 늘어놓기만 하면 "300m 이상" 같은 값이 어느 항목의 값인지 알 수 없다.
# 그래서 거리 값이 든 칸은 '위쪽 제목 칸 + 왼쪽 제목 칸'을 붙여  "▦ 주거밀집지역 (10호 이상): 300m 이상"  꼴의 한 줄로 만든다.
TBL_MARK = "▦ "
_VALUE = re.compile(r"\d[\d,]*(?:\.\d+)?\s*(?:킬로미터|미터|㎞|km|㎝|cm|m)(?![가-힣]*제곱|[²2㎡])")
_SENT = re.compile(r"이격|거리|떨어|띄|부터")
_FOOT = re.compile(r"(?<=[가-힣\)])\s*(?:\d{1,2}\)|[¹²³⁴⁵⁶⁷⁸⁹⁰]+)")


def _norm(x):
    return re.sub(r"\s+", " ", x).strip()


def table_lines(cells):
    """cells: [{r, c, rs, cs, t:[문단 글자…]}] → 줄 목록 (읽는 순서). 거리 값 칸은 제목과 묶어 한 줄로 만든다."""
    cells = [c for c in cells if c is not None]
    for c in cells:
        c["x"] = _norm(" ".join(c["t"]))
    cells = [c for c in cells if c["x"]]
    for c in cells:
        c["ps"] = [t for t in c["t"] if t.strip()]
    if not cells:
        return []
    cells.sort(key=lambda c: (c["r"], c["c"]))
    ncols = max(c["c"] + c["cs"] for c in cells)

    def valuelike(c):
        return bool(_VALUE.search(c["x"])) and not _SENT.search(c["x"])

    first = min((c["r"] for c in cells if valuelike(c)), default=None)
    out = []
    for c in cells:
        if first is None or not valuelike(c) or len(c["x"]) > 100:
            out.extend(c["ps"])                                  # 그 밖의 칸은 예전처럼 문단 그대로
            continue
        left, top = [], []
        for o in cells:
            if o is c or valuelike(o):
                continue
            if o["c"] + o["cs"] <= c["c"] and o["r"] <= c["r"] < o["r"] + o["rs"]:
                left.append(o)                                   # 같은 줄 왼쪽의 행 제목
            elif o["r"] < first and o["r"] < c["r"] and o["c"] < c["c"] + c["cs"] and c["c"] < o["c"] + o["cs"] \
                    and not (ncols > 1 and o["cs"] >= ncols):
                top.append(o)                                    # 위쪽 열 제목 (표 전체를 덮는 표 제목은 제외)
        heads = []
        for o in sorted(left, key=lambda o: o["c"]) + sorted(top, key=lambda o: (o["r"], o["c"])):
            h = _norm(_FOOT.sub("", o["x"]))
            if h and h not in heads:
                heads.append(h)
        head = " ".join(heads)
        if head and len(head) <= 40:
            out.append(TBL_MARK + head + ": " + c["x"])
        else:
            out.extend(c["ps"])                                  # 제목을 믿고 붙이기 어려우면(너무 길면) 그대로
    return out


def _section_lines(raw, lines):
    """hwp 구역 하나(압축을 푼 바이트)에서 문단 글자를 뽑아 lines에 더한다. 표는 칸 위치를 살려서 읽는다."""
    stack = []                                 # 열려 있는 표 (표 안의 표까지)
    i = 0

    def close(tb):
        ls = table_lines(tb["cells"])
        if stack and stack[-1]["cur"] is not None:
            stack[-1]["cur"]["t"].extend(ls)
        else:
            lines.extend(ls)

    while i + 4 <= len(raw):
        h = struct.unpack_from("<I", raw, i)[0]
        i += 4
        tag, lvl, size = h & 0x3FF, (h >> 10) & 0x3FF, h >> 20
        if size == 0xFFF:
            size = struct.unpack_from("<I", raw, i)[0]
            i += 4
        rec = raw[i:i + size]
        i += size
        while stack and lvl <= stack[-1]["lvl"]:        # 같거나 얕은 깊이의 기록이 나오면 표가 끝난 것
            close(stack.pop())
        if tag == 71 and rec[:4] == b" lbt":            # 표 시작
            stack.append({"lvl": lvl, "cells": [], "cur": None, "ready": False})
        elif tag == 77 and stack and lvl == stack[-1]["lvl"] + 1:
            stack[-1]["ready"] = True
        elif tag == 72 and stack and stack[-1]["ready"] and lvl == stack[-1]["lvl"] + 1 and len(rec) >= 16:
            col, row, cs, rs = struct.unpack_from("<4H", rec, 8)
            if row < 500 and col < 200:
                c = {"r": row, "c": col, "cs": max(cs, 1), "rs": max(rs, 1), "t": []}
                stack[-1]["cells"].append(c)
                stack[-1]["cur"] = c
        elif tag == 67:                                 # 문단 글자
            for part in _hwp_para_text(rec).split("\n"):
                part = part.strip()
                if part:
                    if stack and stack[-1]["cur"] is not None:
                        stack[-1]["cur"]["t"].append(part)
                    else:
                        lines.append(part)
    while stack:
        close(stack.pop())


def hwp_lines(data):
    """구형 hwp(5.x) 파일에서 문단별 글자를 뽑는다."""
    import olefile
    ole = olefile.OleFileIO(io.BytesIO(data))
    hdr = ole.openstream("FileHeader").read()
    flags = struct.unpack("<I", hdr[36:40])[0]
    if flags & 2 or flags & 4:
        raise ValueError("암호가 걸렸거나 배포용 문서입니다")
    compressed = bool(flags & 1)
    secs = sorted((e for e in ole.listdir() if len(e) == 2 and e[0] == "BodyText" and re.match(r"Section\d+$", e[1])),
                  key=lambda e: int(e[1][7:]))
    lines = []
    for e in secs:
        raw = ole.openstream("/".join(e)).read()
        if compressed:
            raw = zlib.decompress(raw, -15)
        _section_lines(raw, lines)
    return lines


def _local(tag):
    return tag.rsplit("}", 1)[-1]


def hwpx_lines(data):
    """hwpx(zip+xml) 파일에서 문단별 글자를 뽑는다. 표는 칸 위치를 살려서 읽는다."""
    zf = zipfile.ZipFile(io.BytesIO(data))
    names = sorted((n for n in zf.namelist() if re.match(r"Contents/section\d+\.xml$", n)),
                   key=lambda n: int(re.search(r"(\d+)\.xml$", n).group(1)))
    lines = []

    def para(p, sink):
        own = []

        def flush():
            s = re.sub(r"\s+", " ", "".join(own)).strip()
            own.clear()
            if s:
                sink.append(s)

        for run in p:
            if _local(run.tag) != "run":
                continue
            for c in run:
                t = _local(c.tag)
                if t == "t":
                    own.append("".join(c.itertext()))
                elif t in ("tab", "lineBreak"):
                    own.append(" ")
                elif t == "tbl":
                    flush()
                    cells, ri = [], 0
                    for tr in c:
                        if _local(tr.tag) != "tr":
                            continue
                        ci = 0
                        for tc in tr:
                            if _local(tc.tag) != "tc":
                                continue
                            cell = {"r": ri, "c": ci, "cs": 1, "rs": 1, "t": []}
                            for sl in tc:
                                k = _local(sl.tag)
                                if k == "subList":
                                    for pp in sl:
                                        if _local(pp.tag) == "p":
                                            para(pp, cell["t"])
                                elif k == "cellAddr":
                                    try:
                                        cell["c"], cell["r"] = int(sl.get("colAddr")), int(sl.get("rowAddr"))
                                    except (TypeError, ValueError):
                                        pass
                                elif k == "cellSpan":
                                    try:
                                        cell["cs"], cell["rs"] = max(int(sl.get("colSpan") or 1), 1), max(int(sl.get("rowSpan") or 1), 1)
                                    except ValueError:
                                        pass
                            ci = cell["c"] + cell["cs"]
                            cells.append(cell)
                        ri += 1
                    sink.extend(table_lines(cells))
        flush()

    for n in names:
        root = ET.fromstring(zf.read(n))
        for p in root:
            if _local(p.tag) == "p":
                para(p, lines)
    return lines


def file_lines(data):
    if data[:8] == b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1":
        return hwp_lines(data)
    if data[:4] == b"PK\x03\x04":
        return hwpx_lines(data)
    raise ValueError("한글 문서가 아닙니다")


# ---------------------------------------------------------------- 태양광 관련 규정 고르기
def pick_groups(lines, whole=False):
    """줄 목록에서 태양광 관련 규정 묶음을 고른다.
    - 기준이 되는 말(ANCHOR)이 든 줄과, 그 줄에 딸린 아래 항목(더 깊은 번호)까지를 한 묶음으로 가져온다.
    - whole=True(제목 자체가 태양광 관련)이면 전체를 가져온다."""
    n = len(lines)
    if whole:
        take = list(range(n))
        return [_group(lines, take, None)] if take else []
    used = [False] * n
    groups = []
    for i in range(n):
        if used[i] or not ANCHOR.search(lines[i]):
            continue
        lv = level_of(lines[i])
        base = lv
        if base is None:                    # 번호 없는 줄이면 위쪽에서 가장 가까운 번호 줄을 기준으로 삼는다
            k = i - 1
            while k >= 0 and level_of(lines[k]) is None:
                k -= 1
            base = level_of(lines[k]) if k >= 0 else 1
        take = [i]
        j = i + 1
        while j < n and len(take) < MAX_GROUP_LINES:
            lj = level_of(lines[j])
            if lj is not None and lj <= base:
                break
            take.append(j)
            j += 1
        # 번호 없이 이어지는 앞줄(문장이 줄바꿈된 경우)은 위쪽 번호 줄부터 포함한다
        start = i
        if lv is None:
            k = i - 1
            while k >= 0 and level_of(lines[k]) is None and i - k <= 3:
                k -= 1
            if k >= 0 and level_of(lines[k]) is not None:
                start = k
                take = list(range(k, i)) + take
        ctx = None                          # 이 묶음이 속한 상위 항목(한 줄)을 참고로 붙인다
        k = start - 1
        lvb = level_of(lines[start]) or base
        while k >= 0:
            lk = level_of(lines[k])
            if lk is not None and lk < lvb:
                ctx = lines[k]
                break
            k -= 1
        for t in take:
            used[t] = True
        groups.append(_group(lines, take, ctx))
    return groups


def _group(lines, take, ctx, max_chars=None):
    max_chars = max_chars or MAX_GROUP_CHARS
    take = list(take)
    while len(take) > 1 and level_of(lines[take[-1]]) is None and len(lines[take[-1]].replace(" ", "")) <= 14:
        take.pop()                          # 표 머리글처럼 짧게 딸려 온 끝줄은 뺀다
    out, total = [], 0
    for t in take:
        s = lines[t]
        total += len(s)
        if total > max_chars:
            out.append("…(이하 생략: 원문에서 확인해 주세요)")
            break
        out.append(s)
    g = {"lines": out}
    if ctx:
        g["ctx"] = ctx[:160]
    return g


def clean_groups(groups):
    """같은 내용 겹침을 없애고 전체 분량을 제한한다."""
    seen, out, total = set(), [], 0
    for g in groups:
        key = "".join(g["lines"])[:200]
        if key in seen:
            continue
        seen.add(key)
        sz = sum(len(x) for x in g["lines"])
        if total + sz > MAX_TOTAL_CHARS:
            break
        total += sz
        out.append(g)
    return out


# ---------------------------------------------------------------- 조례 본문에서
def law_groups(blocks):
    """조례 본문(화면용 글 덩어리)에서 태양광 관련 조·항·호를 뽑는다. 결과: [{ref, groups}]"""
    arts = []
    cur = None
    for b in blocks:
        if b.get("k") == "p" and b.get("b"):
            cur = {"ref": b["b"], "lines": []}
            arts.append(cur)
        elif b.get("k") in ("h", "s"):
            cur = None
            if b.get("k") == "s":
                break                       # 부칙은 제외
            continue
        if cur is None:
            continue
        if b.get("k") == "p":
            for part in re.split(r"\r?\n", b.get("t") or ""):
                part = part.strip()
                if part:
                    cur["lines"].append(part)
    out = []
    for a in arts:
        text = a["ref"] + "\n" + "\n".join(a["lines"])
        if not ANCHOR.search(text):
            continue
        # 1차 키워드가 확인된 조문은 그 조문 전체를 담아 둔다. (화면에서 2차 조건: 이격·거리 숫자가 있는 조항만 골라 보여 준다)
        lines, total = [], 0
        for l in a["lines"]:
            total += len(l)
            if total > MAX_GROUP_CHARS or len(lines) >= MAX_GROUP_LINES:
                lines.append("…(이하 생략: 원문에서 확인해 주세요)")
                break
            lines.append(l)
        out.append({"ref": a["ref"], "groups": [{"lines": lines}]})
    return out


# ---------------------------------------------------------------- 본문이 가리키는 별표
_BYL_REF = re.compile(r"별표\s*(\d+)(?:\s*의\s*(\d+))?")


def byl_key(name, no=""):
    """별표 이름(또는 번호)에서 '32', '1의2' 같은 번호 표시를 뽑는다."""
    m = _BYL_REF.search(name or "")
    if m:
        return m.group(1) + ("의" + m.group(2) if m.group(2) else "")
    n = re.sub(r"\D", "", no or "")
    return str(int(n)) if n else ""


_BYL_RANGE = re.compile(r"별표\s*(\d+)\s*(?:의\s*\d+)?\s*(?:~|∼|～|-|부터)\s*(?:별표\s*)?(\d+)")


def byl_keys(name, no=""):
    """별표 하나가 담고 있는 번호들. 대부분 한 개지만 '별표 1~별표 26' 처럼 여러 별표를 한 파일로 묶은 경우는 1부터 26까지 모두 돌려준다."""
    keys = set()
    m = _BYL_RANGE.search(name or "")
    if m:
        a, b = int(m.group(1)), int(m.group(2))
        if 0 < a <= b and b - a <= 80:
            keys.update(str(n) for n in range(a, b + 1))
    if not keys and name and "별표" in name and not _BYL_REF.search(name):
        keys.add("*")      # ‘별표’, ‘[별표]제1종전용주거지역… 외’ 처럼 번호 없이 한 파일에 전부 담아 올린 경우 → 어느 번호를 가리켜도 이 파일이다
    k = byl_key(name, no)
    if k and "*" not in keys:
        keys.add(k)
    return keys


def ref_nums(law):
    """조례 본문의 태양광·발전시설 규정이 '별표 N'을 가리키면 그 번호를 모은다. (영·법 등 다른 법령의 별표는 제외)
    예) '… 태양광발전 및 풍력발전 시설 설치 허가기준은 별표 32와 같다.' → {'32'}"""
    out = set()
    for a in law or []:
        for g in a.get("groups", []):
            for line in g.get("lines", []):
                if not ANCHOR.search(line):
                    continue
                if re.search(r"건축할\s*수\s*(?:있는|없는)\s*건축물|건축물의\s*용도", line) and not re.search(r"이격|거리|허가\s*기준|설치\s*기준", line):
                    continue      # ‘제1종일반주거지역에서 건축할 수 있는 건축물(별표 5)’ 처럼 용도 목록을 가리키는 줄
                for m in _BYL_REF.finditer(line):
                    before = line[max(0, m.start() - 6):m.start()].rstrip()
                    if re.search(r"(?:영|령|법|규칙|」|\))$", before):      # '영 별표 1의2', '「건축법 시행령」 별표 1' 처럼 다른 법령의 별표
                        continue
                    after = line[m.end():m.end() + 12]
                    if re.match(r"\s*\]?\s*제\s*\d+\s*호", after):      # '별표 1의2 제1호가목(3)' 처럼 호·목으로 이어지면 시행령의 개발행위허가기준표다(조례 별표는 이렇게 부르지 않는다)
                        continue
                    if m.group(1) == "1" and m.group(2) == "2" and re.search(r"(?:^|[\s「(\[①-⑳])영(?:\s|$|제|별)|시행령|국토계획법|법\s*제\s*\d+\s*조", line[:m.start()]):      # 앞에 영·시행령·법 조문이 나온 ‘별표 1의2’
                        continue
                    out.add(m.group(1) + ("의" + m.group(2) if m.group(2) else ""))
    return out


def file_groups(data, whole=False):
    """별표 파일에서 태양광 관련 규정을 뽑는다. 결과: groups 목록 (없으면 [])
    whole=True: 조례 본문이 이 별표를 태양광 설치 기준으로 지정한 경우 → 키워드를 따지지 않고 별표 전체를 가져온다."""
    lines = file_lines(data)
    if whole:
        if not lines:
            return [], 0
        return [_group(lines, range(len(lines)), None, max_chars=9000)], len(lines)
    return clean_groups(pick_groups(lines)), len(lines)


# ───────────────────────── 별표 안의 도식(그림) 꺼내기 ─────────────────────────
PIC_EXT = {"jpg": "jpg", "jpeg": "jpg", "png": "png", "gif": "gif"}       # 웹 화면에 바로 보이는 형식만
PIC_MAX_BYTES = 700_000
PIC_MAX_N = 6
_PIC_HEAD = re.compile(r"^\s*(?:\d{1,2}[.)]|[가-힣][.)]|[①-⑳])\s*\S")
_PIC_REL = re.compile(r"태양광|발전\s*시설|이격|거리|산정")


def _pic_caption(recent):
    """그림 바로 앞에 나온 문단들에서 그림 제목(예: '14. 태양광 발전시설의 이격거리 산정 세부기준')을 고른다. 관련 없으면 ''."""
    texts = [t for t in recent if t]
    for t in reversed(texts):
        if _PIC_REL.search(t) and (_PIC_HEAD.search(t) or len(t) <= 60):
            return t[:70]
    for t in reversed(texts):
        if _PIC_REL.search(t):
            return t[:70]
    return ""


def _kind(b):
    if b[:3] == b"\xff\xd8\xff":
        return "jpg"
    if b[:8] == b"\x89PNG\r\n\x1a\n":
        return "png"
    if b[:6] in (b"GIF87a", b"GIF89a"):
        return "gif"
    return ""


def _hwp_pics(data):
    import olefile
    ole = olefile.OleFileIO(io.BytesIO(data))
    hdr = ole.openstream("FileHeader").read()
    flags = struct.unpack("<I", hdr[36:40])[0]
    if flags & 2 or flags & 4:
        return [], 0
    compressed = bool(flags & 1)

    def rd(name):
        raw = ole.openstream(name).read()
        return zlib.decompress(raw, -15) if compressed else raw

    # DocInfo 의 그림 목록: 번호(1부터) → 저장 이름
    binmap, order = {}, 0
    di, i = rd("DocInfo"), 0
    while i + 4 <= len(di):
        h = struct.unpack_from("<I", di, i)[0]
        i += 4
        tag, size = h & 0x3FF, h >> 20
        if size == 0xFFF:
            size = struct.unpack_from("<I", di, i)[0]
            i += 4
        rec = di[i:i + size]
        i += size
        if tag == 0x12 and len(rec) >= 6:
            order += 1
            bid = struct.unpack_from("<H", rec, 2)[0]
            n = struct.unpack_from("<H", rec, 4)[0]
            ext = rec[6:6 + n * 2].decode("utf-16-le", "ignore").lower()
            binmap[bid] = ("BIN%04X.%s" % (bid, ext), ext)
    secs = sorted((e for e in ole.listdir() if len(e) == 2 and e[0] == "BodyText" and re.match(r"Section\d+$", e[1])),
                  key=lambda e: int(e[1][7:]))
    found, skipped, recent = [], 0, []
    for e in secs:
        raw, i = rd("/".join(e)), 0
        while i + 4 <= len(raw):
            h = struct.unpack_from("<I", raw, i)[0]
            i += 4
            tag, size = h & 0x3FF, h >> 20
            if size == 0xFFF:
                size = struct.unpack_from("<I", raw, i)[0]
                i += 4
            rec = raw[i:i + size]
            i += size
            if tag == 67:
                for part in _hwp_para_text(rec).split("\n"):
                    part = part.strip()
                    if part:
                        recent.append(part)
                del recent[:-10]
            elif tag == 85 and len(rec) >= 73:
                bid = struct.unpack_from("<H", rec, 71)[0]
                found.append((bid, _pic_caption(recent)))
    out, seen = [], set()
    for bid, cap in found:
        if not cap or bid in seen or bid not in binmap:
            continue
        seen.add(bid)
        nm, ext = binmap[bid]
        try:
            b = ole.openstream("BinData/" + nm).read()
        except Exception:
            continue
        k = _kind(b)
        if not k:
            try:
                b = zlib.decompress(b, -15)
                k = _kind(b)
            except Exception:
                k = ""
        if not k or len(b) > PIC_MAX_BYTES:
            skipped += 1
            continue
        out.append({"ext": k, "bytes": b, "cap": cap})
    return out, skipped


def _hwpx_pics(data):
    zf = zipfile.ZipFile(io.BytesIO(data))
    names = sorted((n for n in zf.namelist() if re.match(r"Contents/section\d+\.xml$", n)),
                   key=lambda n: int(re.search(r"(\d+)\.xml$", n).group(1)))
    media = {}
    for n in zf.namelist():
        if n.startswith("BinData/"):
            media[re.sub(r"\.[^.]+$", "", n.split("/", 1)[1])] = n
    found, recent = [], []
    for sn in names:
        root = ET.fromstring(zf.read(sn))
        for el in root.iter():
            t = _local(el.tag)
            if t == "t":
                txt = re.sub(r"\s+", " ", "".join(el.itertext())).strip()
                if txt:
                    recent.append(txt)
                    del recent[:-10]
            elif t == "img" and el.get("binaryItemIDRef"):
                found.append((el.get("binaryItemIDRef"), _pic_caption(recent)))
    out, skipped, seen = [], 0, set()
    for ref, cap in found:
        if not cap or ref in seen or ref not in media:
            continue
        seen.add(ref)
        b = zf.read(media[ref])
        k = _kind(b)
        if not k or len(b) > PIC_MAX_BYTES:
            skipped += 1
            continue
        out.append({"ext": k, "bytes": b, "cap": cap})
    return out, skipped


def file_pics(data):
    """별표 파일 안의 그림 중 태양광·이격거리와 관련된 것을 꺼낸다. 결과: (그림 목록 [{ext, bytes, cap}], 표시할 수 없어 건너뛴 수)"""
    try:
        if data[:8] == b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1":
            pics, sk = _hwp_pics(data)
        elif data[:4] == b"PK\x03\x04":
            pics, sk = _hwpx_pics(data)
        else:
            return [], 0
    except Exception:
        return [], 0
    uniq, seen = [], set()
    for p in pics:
        h = hash(p["bytes"])
        if h in seen:
            continue
        seen.add(h)
        uniq.append(p)
    return uniq[:PIC_MAX_N], sk
