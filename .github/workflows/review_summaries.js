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
  const f = [], t = r.text || "";
  if (NONSOL.test(t) && !/태양\s*광/.test(t)) f.push("풍력등혼입?");
  if (/[「」『』]/.test(t)) f.push("법령인용남음");
  if (/(^|\s)제\s*\d+\s*조[^가-힣]{0,6}(에\s*따른|에\s*따라)/.test(t)) f.push("조항인용조각");
  if (/[)）]\s*\d{1,2}\.\s*$|[가-힣]\d{1,2}\.\s*$/.test(t)) f.push("끝에번호붙음");
  if ((t.match(/\(/g) || []).length !== (t.match(/\)/g) || []).length) f.push("괄호불균형");
  if (/^[^가-힣A-Za-z0-9…(“"‘\u2018「]/.test(t)) f.push("문장시작이상");
  if (/(?:부지|대지|토지|사업\s*부지)\s*경계|경계선/.test(r.cl || "") && !/경계/.test(t)) f.push("경계표현빠짐!");      // ‘부지 경계로부터’ 같은 기준점 표현이 요약에서 빠졌는지
  if (t.length > 230) f.push("너무김");
  if (r.cat === "발전시설 설치기준" && /주택|주거|도로|문화|하천|호수|취락|학교/.test(t.slice(0, 80))) f.push("이름오류?");
  return f;
}
let total = 0, empty = 0, flagged = 0, out = [], bad = [];
fs.readdirSync(path.join(root, "solar")).filter(f => f.endsWith(".json")).sort().forEach(f => {
  let d; try { d = JSON.parse(fs.readFileSync(path.join(root, "solar", f), "utf8")); } catch (e) { return; }
  total++;
  const id = f.replace(".json", ""), nm = name[id] || id;
  let rows = []; try { rows = summarize(d); } catch (e) { bad.push(nm + " — 요약 중 오류: " + e.message); return; }
  const hasSrc = (d.law || []).some(x => (x.groups || []).length) || (d.byl || []).some(x => (x.groups || []).length);
  const lines = [], fl = [];
  rows.forEach(r => { const g = flags(r); if (g.length) fl.push(r.cat + ": " + g.join(",")); lines.push("   " + (g.length ? "[점검:" + g.join(",") + "] " : "") + r.cat + " | " + (r.text || "")); });
  const st = "분석 v" + d.v + (d.unread && d.unread.length ? ", 못읽은 별표 " + d.unread.length : "") + ", 별표 " + (d.bylTotal || 0) + "건" + (d.refMiss ? ", 본문지정별표 대기" : "");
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
const head = "조례 " + total + "건 점검 / 요약 없음 " + empty + "건 / [점검] 표시가 붙은 조례 " + flagged + "건\n(★ 표시와 [점검:…] 줄부터 보시면 됩니다)\n" + (bad.length ? "\n요약 중 오류:\n" + bad.join("\n") + "\n" : "") + "\n";
fs.writeFileSync("review.txt", head + out.join("\n"), "utf8");
console.log(head);
