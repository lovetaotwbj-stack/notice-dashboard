// 요약 일괄 점검(읽기 전용): 저장된 태양광 분석(data/ordin/solar/*.json)에 화면과 똑같은 요약 규칙(index.html 의 summarize)을 적용해
// 전국 조례의 요약 결과를 한 파일(review.txt)로 만들고, 이상해 보이는 줄에 [점검] 표시를 붙입니다. 아무것도 저장·수정하지 않습니다.
const fs = require("fs"), path = require("path");
const L = fs.readFileSync("index.html", "utf8").split("\n");
const a = L.findIndex(x => x.includes("var LV = ")), b = L.findIndex(x => x.includes("function renderSummary"));
if (a < 0 || b < 0) { console.log("index.html 에서 요약 규칙을 찾지 못했습니다."); process.exit(1); }
const summarize = new Function(L.slice(a, b).join("\n") + "\nreturn summarize;")();
const root = "data/ordin";
let items = []; try { items = JSON.parse(fs.readFileSync(path.join(root, "index.json"), "utf8")).items || []; } catch (e) {}
const name = {}; items.forEach(i => { name[String(i.alrNo)] = (i.org || "") + " " + (i.name || ""); });
const NONSOL = /풍력|풍차|풍황|풍속|블레이드|터빈|정온\s*시설|수력|조력|지열|연료전지|바이오|화력|원자력|열병합/;
function flags(r) {
  if (r.def) return [];      // 용어 풀이 줄은 거리 기준이 아니므로 점검 대상에서 뺀다
  const f = [], t = r.text || "";
  if (NONSOL.test(t) && !/태양\s*(?:광|에너지)/.test(t)) f.push("풍력등혼입?");
  if (/[「」『』]/.test(t)) f.push("법령인용남음");
  if (/(^|\s)제\s*\d+\s*조[^가-힣]{0,6}(에\s*따른|에\s*따라)/.test(t)) f.push("조항인용조각");
  if (/[)）]\s*\d{1,2}\.\s*$|[가-힣]\d{1,2}\.\s*$/.test(t)) f.push("끝에번호붙음");
  if ((t.match(/\(/g) || []).length !== (t.match(/\)/g) || []).length) f.push("괄호불균형");
  if (/^[^가-힣A-Za-z0-9…(“"‘\u2018「]/.test(t)) f.push("문장시작이상");
  if (/<\s*삭제[^>]*>\s*\.?\s*$/.test(t)) f.push("삭제조항표시됨!");
  const dm = /\d[\d,.]*\s*(?:미터|킬로미터|m|㎞|km)/.exec(t), cl0 = r.cl || "", di = dm ? cl0.indexOf(dm[0]) : -1;
  const near = di >= 0 ? cl0.slice(Math.max(0, di - 45), di) : cl0;      // 한 문장에 대상이 둘 이상이면, 이 줄의 거리 바로 앞에 경계 표현이 있을 때만 ‘빠졌다’고 본다
  if (/(?:부지|대지|토지|사업\s*부지)\s*경계|경계선/.test(near) && !/경계/.test(t)) f.push("경계표현빠짐!");      // ‘부지 경계로부터’ 같은 기준점 표현이 요약에서 빠졌는지
  if (!/태양|발전|재생\s*에너지|공작물/.test(r.cl || "")) f.push("태양광말없음");      // 그 조항 문장에 태양광·발전 말이 전혀 없는 줄(관계없는 조항에서 딸려 온 것일 수 있음)
  if (t.length > 230) f.push("너무김");
  if (r.cat === "발전시설 설치기준" && /주택|주거|도로|문화|국가유산|하천|저수지|호수|해안|관광|취락|학교/.test(t) && !/완충|울타리|차폐|식재|완화|유지관리/.test(t)) f.push("설치기준인데대상어있음!");      // 예: ‘주요관광지…에 해당하는 경우 부지 경계선으로부터 500미터’(고성군)가 설치기준으로 분류됨
  if (/(?:하며|이며|으며|하고|이고|하여|하되|하면|며)$/.test(r.cat) || /경우|것$|한다$/.test(r.cat) || r.cat.length > 14) f.push("항목이름이문장조각!");      // 예: ‘하며’(고성군)
  if (/부지\s*경계|대지\s*경계|토지\s*경계|경계선/.test(t) && r.cat !== "발전시설 설치기준" && !(r.basis || []).some(x => /부지 경계/.test(x))) f.push("기준점꼬리표없음");
  return f;
}
const EXC_BAD = /\u2039|\u203a|\[(?:본조신설|제목개정|전문개정|개정|신설|삭제)|<\s*(?:개정|신설)/;
function excFlags(x, rows) {
  const f = [];
  if (EXC_BAD.test(x.t)) f.push("개정표시남음");
  if (x.t.length > 600) f.push("너무김");
  const m = /^(?:[가-힣]{1,8}(?:은|는)\s+)?제\s*(\d+)\s*항[^가-힣]{0,4}(?:및|,)?[^가-힣]{0,6}에도\s*불구/.exec(x.t);
  if (m && x.cats.length > 1) f.push("제" + m[1] + "항예외가" + x.cats.length + "개항목에걸림(확인)");
  if (!/[가-힣]/.test(x.t.slice(0, 10)) || x.t.length < 12) f.push("예외문장짧음(대상불명?)");
  return f;
}
const IMPORTANT = ["삭제조항표시됨!", "설치기준인데대상어있음!", "항목이름이문장조각!", "경계표현빠짐!", "풍력등혼입?", "예외누락?"];      // 새로 생기면 알림(실행 실패 표시)을 보낼 심각한 종류
const sigs = [];      // "조례번호|항목|점검종류" — 지난번 점검과 비교해 ‘새로 생긴 의심’을 찾는 데 쓴다
let total = 0, empty = 0, flagged = 0, out = [], bad = [], cnt = {}, excTotal = 0, picTotal = 0;
function count(tag) { const k = tag.replace(/\d+/g, "N"); cnt[k] = (cnt[k] || 0) + 1; }
fs.readdirSync(path.join(root, "solar")).filter(f => f.endsWith(".json")).sort().forEach(f => {
  let d; try { d = JSON.parse(fs.readFileSync(path.join(root, "solar", f), "utf8")); } catch (e) { return; }
  total++;
  const id = f.replace(".json", ""), nm = name[id] || id;
  let rows = []; try { rows = summarize(d); } catch (e) { bad.push(nm + " — 요약 중 오류: " + e.message); return; }
  const hasSrc = (d.law || []).some(x => (x.groups || []).length) || (d.byl || []).some(x => (x.groups || []).length);
  const lines = [], fl = [];
  rows.forEach(r => { const g = flags(r); g.forEach(count); g.filter(x => IMPORTANT.includes(x)).forEach(x => sigs.push(id + "|" + r.cat + "|" + x)); if (g.length) fl.push(r.cat + ": " + g.join(",")); lines.push("   " + (g.length ? "[점검:" + g.join(",") + "] " : "") + r.cat + " | " + (r.text || "")); if (g.length) lines.push("        ↳ 출처 " + (r.src || "?") + " / 조항 원문: " + String(r.cl || "").replace(/\s+/g, " ").slice(0, 260)); });
  const exs = rows.excs || [], srcText = [].concat((d.law || []), (d.byl || [])).map(x => (x.groups || []).map(g => (g.lines || []).join(" ")).join(" ")).join(" ");
  exs.forEach(x => {
    excTotal++; const g = excFlags(x, rows); g.forEach(count); if (g.length) fl.push("예외: " + g.join(","));
    lines.push("   " + (g.length ? "[점검:" + g.join(",") + "] " : "") + (x.cats.length === 1 ? "예외(" + x.cats[0] + " 뒤에 붙음)" : "예외조항(맨 아래 · " + x.cats.join("·") + ")") + " | " + x.t.replace(/\n/g, " / ").slice(0, 300));
  });
  const sg0 = sigs.length;
  if (!exs.length && rows.length && (srcText.match(/제\s*\d+\s*항(?:\s*(?:및|,)\s*제\s*\d+\s*항)?(?:제\s*\d+\s*호)?에도\s*불구[^]{0,300}/g) || []).some(m => /\d\s*(?:미터|m)/.test(m.split(/[다것]\./)[0]))) { fl.push("예외누락?"); count("예외누락?"); sigs.push(id + "|예외|예외누락?"); lines.push("   [점검:예외누락?] 원문에 ‘제N항에도 불구하고’가 있는데 요약에는 예외가 없습니다"); }
  const pics = (d.byl || []).reduce((n, x) => n + ((x.pics || []).length), 0); if (pics) { picTotal++; lines.push("   (도식 그림 " + pics + "장 포함)"); }
  const st = "분석 v" + d.v + (d.unread && d.unread.length ? ", 못읽은 별표 " + d.unread.length : "") + ", 별표 " + (d.bylTotal || 0) + "건" + (d.refMiss ? ", 본문지정별표 대기" + (d.refNums && d.refNums.length ? "(본문이 가리키는 별표: " + d.refNums.join("·") + ")" : "") : "");
  if (!rows.length) { empty++; if (hasSrc) fl.push("원문은 있으나 요약 0줄"); }
  if (fl.length) flagged++;
  out.push((fl.length ? "★ " : "") + nm + " (" + st + ")" + (rows.length ? "" : "  — 요약 없음" + (hasSrc ? " (원문 묶음은 있음)" : "")));
  out.push(...lines);
  if (!rows.length && hasSrc) {      // 원문은 있는데 요약이 0줄인 곳은 원문 앞부분을 보여 준다(어떤 줄이 요약에서 빠졌는지 보려고)
    let n = 0;
    (d.law || []).forEach(x => (x.groups || []).forEach(g => { if (n < 3) { out.push("   [원문 본문 " + String(x.ref || "").slice(0, 24) + "] " + (g.lines || []).join(" ").replace(/\s+/g, " ").slice(0, 260)); n++; } }));
    (d.byl || []).forEach(x => (x.groups || []).forEach(g => { if (n < 3) { out.push("   [원문 별표 " + String(x.name || "").slice(0, 24) + "] " + (g.lines || []).join(" ").replace(/\s+/g, " ").slice(0, 260)); n++; } }));
  }
  out.push("");
});
const cs = Object.keys(cnt).sort((x, y) => cnt[y] - cnt[x]).map(k => "  " + k + " " + cnt[k] + "건").join("\n");
const head = "조례 " + total + "건 점검 / 요약 없음 " + empty + "건 / [점검] 표시가 붙은 조례 " + flagged + "건 / 예외 문장 " + excTotal + "개 / 도식 그림이 있는 조례 " + picTotal + "건\n(★ 표시와 [점검:…] 줄부터 보시면 됩니다)\n점검 종류별 개수:\n" + (cs || "  (없음)") + "\n" + (bad.length ? "\n요약 중 오류:\n" + bad.join("\n") + "\n" : "") + "\n";
// ── 수집 상태 확인: 법제처 접속 실패 등 ‘수집 문제’와 ‘요약 규칙 문제’를 섞지 않기 위해 먼저 자료가 건강한지 본다 ──
const statsPath = path.join("data", "review_stats.json");
let st0 = null; try { st0 = JSON.parse(fs.readFileSync(statsPath, "utf8")); } catch (e) {}
const today = new Date(Date.now() + 9 * 3600e3).toISOString().slice(0, 16).replace("T", " ");
const problems = [];      // 수집 쪽 문제(요약 규칙과 무관)
let upd = null; try { upd = JSON.parse(fs.readFileSync(path.join(root, "index.json"), "utf8")).updated; } catch (e) {}
if (!upd) problems.push("조례 목록(data/ordin/index.json)을 읽지 못했습니다");
else { const age = (Date.now() + 9 * 3600e3 - Date.parse(upd.replace(" ", "T") + ":00Z")) / 3600e3; if (age > 30) problems.push("조례 수집이 " + Math.round(age) + "시간째 갱신되지 않았습니다(마지막 갱신 " + upd + ")"); }
const prevTotal = st0 && st0.history && st0.history.length ? st0.history[st0.history.length - 1].total : 0;
if (!total) problems.push("분석 결과 파일이 하나도 없습니다");
else if (prevTotal && total < prevTotal * 0.9) problems.push("분석된 조례가 지난 점검(" + prevTotal + "건)보다 크게 줄었습니다(" + total + "건)");
const healthy = !problems.length;
// 아직 다 못 읽은 조례(별표 못 읽음·본문 지정 별표 대기)는 ‘사라졌다가 다시 나타난’ 의심이 새 의심으로 잡히지 않도록 지난 기록을 이어받는다
const incomplete = new Set(); (st0 && st0.pend || []).forEach(x => incomplete.add(x));
const pendNow = [];
fs.readdirSync(path.join(root, "solar")).filter(f => f.endsWith(".json")).forEach(f => { try { const d = JSON.parse(fs.readFileSync(path.join(root, "solar", f), "utf8")); if ((d.unread && d.unread.length) || d.refMiss) pendNow.push(f.replace(".json", "")); } catch (e) {} });
const prevSigs = (st0 && st0.last) || [];
const carry = prevSigs.filter(k => pendNow.includes(k.split("|")[0]) && !sigs.includes(k));
const sigsAll = sigs.concat(carry);
const prev = new Set(prevSigs), fresh = st0 && healthy ? sigsAll.filter(x => !prev.has(x)) : [], gone = st0 ? [...prev].filter(x => !sigsAll.includes(x)) : [];
if (healthy) {      // 수집이 이상한 날에는 기준(지난 기록)을 바꾸지 않는다
  const hist = ((st0 && st0.history) || []).concat([{ at: today, total, empty, flagged, important: sigsAll.length, counts: cnt }]).slice(-120);
  try { fs.writeFileSync(statsPath, JSON.stringify({ updated: today, last: sigsAll, pend: pendNow, history: hist }), "utf8"); } catch (e) {}
}
const nm2 = k => { const [id, cat, fl] = k.split("|"); return (name[id] || id) + " · " + cat + " · " + fl; };
const newTxt = !st0 || !healthy ? "" : fresh.length ? "새로 생긴 의심 " + fresh.length + "건 (지난 점검 대비)\n" + fresh.slice(0, 60).map(k => "  + " + nm2(k)).join("\n") + "\n" : "";
fs.writeFileSync("review-new.txt", newTxt, "utf8");
const probTxt = healthy ? "" : "※ 수집 문제로 이번 점검의 ‘새 의심’ 비교는 건너뛰었습니다(요약 규칙 문제가 아닙니다).\n" + problems.map(x => "  - " + x).join("\n") + "\n  → 법제처 접속이 막혔을 때 생기는 현상입니다. ‘조례 수집’ 실행 기록을 확인해 보세요. 수집이 정상으로 돌아오면 자동으로 다시 비교합니다.\n";
fs.writeFileSync("review-collect-problem.txt", probTxt, "utf8");
const trend = probTxt ? probTxt : (!st0 ? "첫 점검입니다(비교할 이전 기록 없음). 이번 결과를 기준으로 저장했습니다.\n" : "지난 점검 대비: 새 의심 " + fresh.length + "건, 해소 " + gone.length + "건\n") + (newTxt ? "\n" + newTxt : "");
fs.writeFileSync("review.txt", head + "\n" + trend + "\n" + out.join("\n"), "utf8");
fs.writeFileSync("review-summary.md", "### 요약 자동 점검 (" + today + ")\n\n- 조례 " + total + "건 · 요약 없음 " + empty + "건 · 점검 표시 " + flagged + "건\n- " + (probTxt ? "**수집 문제로 비교 건너뜀** (요약 오류 아님)" : !st0 ? "첫 점검(기준 저장)" : "새 의심 **" + fresh.length + "건**, 해소 " + gone.length + "건") + "\n" + (probTxt ? "\n```\n" + probTxt + "```\n" : "") + "\n점검 종류별 개수:\n```\n" + (cs || "(없음)") + "\n```\n" + (newTxt ? "\n```\n" + newTxt + "```\n" : ""), "utf8");
console.log(head);
