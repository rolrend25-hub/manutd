// 맨유 PL 실시간 스코어 중계 함수 (Vercel Serverless Function)
//
// GET /api/live → 맨유의 현재(또는 가장 가까운) PL 경기 스코어·진행 시간·득점자·퇴장
//
// - 출처: FPL 공개 API (키 없음). FPL 은 브라우저 직접 호출(CORS)을 막아 두어서 이 함수가 대신 받아 전달한다.
// - Vercel CDN 캐시 30초 → 방문자가 많아도 FPL 호출은 최대 분당 2회 남짓.
// - 선수 이름표(bootstrap-static, 용량 큼)는 함수 인스턴스 메모리에 6시간 보관.
// - LLM 호출 없음, 비밀값 없음.

const FPL = "https://fantasy.premierleague.com/api";
const UA = { "User-Agent": "Mozilla/5.0 (manutd-fan-site live proxy)" };
const ALLOWED_ORIGINS = [
  "https://rolrend25-hub.github.io",
  "http://127.0.0.1:8765", // 로컬 미리보기
  "http://localhost:8765",
];
const BOOT_TTL_MS = 6 * 3600e3;
let bootCache = { at: 0, data: null };

async function getJson(url) {
  const r = await fetch(url, { headers: UA });
  if (!r.ok) throw new Error(`FPL ${r.status} ${url}`);
  return r.json();
}

async function getBoot() {
  if (bootCache.data && Date.now() - bootCache.at < BOOT_TTL_MS) return bootCache.data;
  const b = await getJson(`${FPL}/bootstrap-static/`);
  // 필요한 것만 남겨 메모리 절약
  const data = {
    teams: b.teams.map((t) => ({ id: t.id, name: t.name, short: t.short_name })),
    players: Object.fromEntries(b.elements.map((e) => [e.id, e.web_name])),
  };
  bootCache = { at: Date.now(), data };
  return data;
}

// 순수 함수: FPL 데이터 → 응답 (테스트하기 쉽도록 네트워크와 분리)
function buildPayload(boot, fixtures, nowMs) {
  const mun = boot.teams.find((t) => t.short === "MUN");
  if (!mun) return { match: null, reason: "MUN team not found" };
  const team = Object.fromEntries(boot.teams.map((t) => [t.id, t]));
  const mine = fixtures
    .filter((f) => f.kickoff_time && (f.team_h === mun.id || f.team_a === mun.id))
    .sort((a, b) => Date.parse(a.kickoff_time) - Date.parse(b.kickoff_time));
  if (!mine.length) return { match: null, reason: "no fixtures" };

  // 우선순위: 진행 중 → 킥오프 3시간 이내에 끝난 경기 → 다음 경기
  const live = mine.find((f) => f.started && !f.finished_provisional && !f.finished);
  const recent = mine.filter((f) => (f.finished_provisional || f.finished) && nowMs - Date.parse(f.kickoff_time) < 3 * 3600e3).pop();
  const next = mine.find((f) => !f.started);
  const f = live || recent || next;
  if (!f) return { match: null, reason: "season over" };

  const status = !f.started ? "pre" : (f.finished_provisional || f.finished) ? "ft" : "live";
  const stat = (id) => (f.stats || []).find((s) => s.identifier === id) || { h: [], a: [] };
  const name = (el) => boot.players[el] || `#${el}`;
  const goals = [];
  for (const side of ["h", "a"]) {
    for (const g of stat("goals_scored")[side]) goals.push({ side, player: name(g.element), n: g.value, og: false });
    // 자책골은 상대 팀 득점으로 표시
    for (const g of stat("own_goals")[side]) goals.push({ side: side === "h" ? "a" : "h", player: name(g.element), n: g.value, og: true });
  }
  const reds = [];
  for (const side of ["h", "a"]) for (const r of stat("red_cards")[side]) reds.push({ side, player: name(r.element) });
  const side = (id, score) => ({ name: team[id] ? team[id].name : String(id), short: team[id] ? team[id].short : "", is_mu: id === mun.id, score: score });

  return {
    match: {
      fpl_id: f.id,
      gw: f.event,
      kickoff_utc: f.kickoff_time,
      status,
      minute: f.minutes || 0,
      home: side(f.team_h, f.team_h_score),
      away: side(f.team_a, f.team_a_score),
      goals,
      reds,
    },
  };
}

async function handler(req, res) {
  const origin = req.headers.origin || "";
  if (ALLOWED_ORIGINS.includes(origin)) res.setHeader("Access-Control-Allow-Origin", origin);
  res.setHeader("Vary", "Origin");
  if (req.method === "OPTIONS") { res.statusCode = 204; return res.end(); }
  if (req.method !== "GET") { res.statusCode = 405; return res.end(); }
  try {
    const [boot, fixtures] = await Promise.all([getBoot(), getJson(`${FPL}/fixtures/`)]);
    const body = { ok: true, source: "FPL", fetched_utc: new Date().toISOString(), ...buildPayload(boot, fixtures, Date.now()) };
    res.setHeader("Cache-Control", "public, max-age=0, s-maxage=30, stale-while-revalidate=30");
    res.setHeader("Content-Type", "application/json; charset=utf-8");
    res.statusCode = 200;
    res.end(JSON.stringify(body));
  } catch (e) {
    res.setHeader("Cache-Control", "public, max-age=0, s-maxage=10");
    res.setHeader("Content-Type", "application/json; charset=utf-8");
    res.statusCode = 502;
    res.end(JSON.stringify({ ok: false, error: String(e && e.message || e) }));
  }
}

module.exports = handler;
module.exports.buildPayload = buildPayload;
