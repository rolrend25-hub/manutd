"""경기 알림 발송 (STEP 3) — GitHub Actions 30분마다 실행.

채널 (설정된 것만, 채널마다 따로 중복 방지)
  kakao_memo  카카오톡 '나와의 채팅' (KAKAO_REFRESH_TOKEN·KAKAO_REST_API_KEY)
  telegram    텔레그램 봇 전용 대화방 (TELEGRAM_BOT_TOKEN·TELEGRAM_CHAT_ID) — 2026-11-29 추가

보내는 것
  REMIND_D1       킥오프 24시간 전 (~ 킥오프 3시간 전까지 늦게라도)
  REMIND_H1       킥오프 1시간 전 (실행 주기가 30분이라 90분 전부터 보냄)
  KICKOFF_CHANGE  킥오프 시간 변경·확정·연기 (etl/fetch_fixtures.py 가 notifications 에 대기열로 넣음)
  RESULT          경기 종료 결과 요약 (STEP 4) — match_analyses.summary_ko + 최고 활약·순위·다음 경기
                  PL 은 FPL 상세 확정(details_synced=1) 후, 늦어지면 킥오프 6시간 뒤. 최근 2일 경기만

중복 방지: 보낸 기록을 notifications 테이블(match_id, kind, channel 고유)에 남기고 DB 를 커밋.
새 채널을 처음 켜면 최근 2일 안의 경기 결과(RESULT)는 그 채널로 한 번 보내질 수 있음.
킥오프 시간이 미정(kickoff_confirmed=0)인 경기는 리마인드하지 않음.

사용법:  python notify/send_alerts.py [--dry-run]
GitHub Actions 에서는 DB 를 바꿨으면 GITHUB_OUTPUT 에 changed=true 기록 (→ 검증·커밋 단계 실행).
"""
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "etl"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import connect, load_env, utc_now  # noqa: E402
import kakao  # noqa: E402
import telegram  # noqa: E402

SEOUL, LONDON = ZoneInfo("Asia/Seoul"), ZoneInfo("Europe/London")
WEEKDAY_KO = "월화수목금토일"
MU = "Man United"
UPCOMING = ("SCHEDULED", "TIMED")

RESULT_LOOKBACK = timedelta(days=2)      # 이보다 오래된 경기 결과는 보내지 않음 (첫 실행 시 몰아 보내기 방지)
RESULT_FALLBACK = timedelta(hours=6)     # PL 상세 확정이 늦어도 킥오프 후 이 시간이 지나면 발송

# (kind, 킥오프 기준 보내기 시작 시점, 이 시점 이후로는 안 보냄)
WINDOWS = [
    ("REMIND_D1", timedelta(hours=24), timedelta(hours=3)),
    ("REMIND_H1", timedelta(minutes=90), timedelta(0)),
]


def parse(ts: str) -> datetime:
    return datetime.fromisoformat(ts.replace("Z", "+00:00"))


def fmt(dt: datetime, tz) -> str:
    d = dt.astimezone(tz)
    return f"{d:%m/%d}({WEEKDAY_KO[d.weekday()]}) {d:%H:%M}"


def teams(m) -> str:
    return f"{MU} vs {m['opponent_name']}" if m["home_away"] != "A" else f"{m['opponent_name']} vs {MU}"


def comp_line(m) -> str:
    comp = m["comp_name"] or m["competition_code"]
    rnd = f" {m['matchday']}R" if m["matchday"] and m["competition_code"] == "PL" else ""
    return f"{comp}{rnd} · {'홈' if m['home_away'] == 'H' else '원정'}"


def times(ko: datetime) -> str:
    return f"🇰🇷 {fmt(ko, SEOUL)}\n🇬🇧 {fmt(ko, LONDON)}"


def reminder_text(kind: str, m) -> str:
    ko = parse(m["kickoff_utc"])
    head = "⚽ 내일 맨유 경기" if kind == "REMIND_D1" else "⏰ 1시간 후 킥오프!"
    if kind == "REMIND_D1" and ko.astimezone(SEOUL).date() == datetime.now(SEOUL).date():
        head = "⚽ 오늘 맨유 경기"
    return f"{head}\n{teams(m)}\n{comp_line(m)}\n{times(ko)}"


def change_text(m, old_ref: str | None) -> str:
    old_ko, old_status, old_conf = (old_ref or "||").split("|")[:3]
    ko = parse(m["kickoff_utc"])
    if m["status"] == "POSTPONED":
        return f"⚠ 경기 연기\n{teams(m)}\n{comp_line(m)}\n새 일정이 나오면 다시 알려 드립니다."
    if old_status == "POSTPONED":
        head = "📅 연기 경기 새 일정"
    elif old_conf == "0":
        head = "📅 킥오프 시간 확정"
    else:
        head = "🔔 경기 시간 변경"
    lines = [head, teams(m), comp_line(m)]
    if old_ko and old_conf != "0" and old_status != "POSTPONED":
        lines.append(f"이전: {fmt(parse(old_ko), SEOUL)} (한국)")
        lines.append(f"변경: {fmt(ko, SEOUL)} (한국)")
        lines.append(f"🇬🇧 {fmt(ko, LONDON)}")
    else:
        lines.append(times(ko))
    return "\n".join(lines)


def result_text(con, m, limit: int = kakao.TEXT_LIMIT) -> str | None:
    a = con.execute("SELECT summary_ko, player_of_match FROM match_analyses WHERE match_id=?", (m["id"],)).fetchone()
    if not a or not a["summary_ko"]:
        return None
    mark = {"W": "✅ 승리", "D": "➖ 무승부", "L": "❌ 패배"}.get(m["result"], "🏁 경기 종료")
    lines = [f"{mark} · 경기 종료", *a["summary_ko"].split(" · ")]
    if a["player_of_match"]:
        lines.append(f"최고 활약: {a['player_of_match']}")
    if m["competition_code"] == "PL":
        r = con.execute("""SELECT l.position, l.points, l.played FROM league_table l JOIN teams t ON t.id=l.team_id
                           WHERE l.season=? AND l.competition_code='PL' AND t.team_fd_id=66""", (m["season"],)).fetchone()
        if r:
            lines.append(f"PL 순위: {r['position']}위 (승점 {r['points']}, {r['played']}경기)")
    n = con.execute("""SELECT * FROM matches WHERE kickoff_utc > ? AND status IN ('SCHEDULED','TIMED')
                       ORDER BY kickoff_utc LIMIT 1""", (m["kickoff_utc"],)).fetchone()
    if n:
        when = fmt(parse(n["kickoff_utc"]), SEOUL) if n["kickoff_confirmed"] else "시간 미정"
        lines.append(f"다음: vs {n['opponent_name']} ({'홈' if n['home_away'] == 'H' else '원정'}) {when}")
    text = "\n".join(lines)
    while len(text) > limit and len(lines) > 2:  # 길면 뒤쪽 부가 정보부터 뺌 (카드 → 순위 …)
        drop = next((i for i, ln in enumerate(lines) if ln.startswith("카드:")), None)
        lines.pop(drop if drop is not None else -1)
        text = "\n".join(lines)
    return text


def due_messages(con, now: datetime, channel: str, limit: int) -> list[tuple]:
    """[(match_row, kind, text, old_ref)] — 지금 보내야 할 것."""
    rows = con.execute(
        """SELECT m.*, c.name AS comp_name FROM matches m
           LEFT JOIN competitions c ON c.code = m.competition_code
           WHERE m.kickoff_utc BETWEEN ? AND ?""",
        ((now - timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%SZ"),
         (now + timedelta(days=400)).strftime("%Y-%m-%dT%H:%M:%SZ"))).fetchall()
    sent = {(r["match_id"], r["kind"]): r for r in con.execute(
        "SELECT * FROM notifications WHERE channel=?", (channel,))}
    out = []
    for m in rows:
        ko = parse(m["kickoff_utc"])
        # 1) 일정 변경 안내 (대기열) — 이미 지난 경기면 보내지 않고 건너뜀
        ch = sent.get((m["id"], "KICKOFF_CHANGE"))
        if ch is not None and ch["status"] == "pending":
            if m["status"] == "POSTPONED" or ko > now:
                out.append((m, "KICKOFF_CHANGE", change_text(m, ch["external_ref"]), ch["external_ref"]))
            else:
                out.append((m, "KICKOFF_CHANGE", None, ch["external_ref"]))  # skipped
        # 2) 경기 결과 (STEP 4)
        if (m["status"] == "FINISHED" and (m["id"], "RESULT") not in sent
                and now - RESULT_LOOKBACK <= ko <= now
                and (m["competition_code"] != "PL" or m["details_synced"] or now >= ko + RESULT_FALLBACK)):
            text = result_text(con, m, limit)
            if text:
                out.append((m, "RESULT", text, None))
        # 3) 리마인드
        if m["status"] not in UPCOMING or not m["kickoff_confirmed"]:
            continue
        for kind, start, stop in WINDOWS:
            if (m["id"], kind) in sent and sent[(m["id"], kind)]["status"] in ("sent", "skipped"):
                continue
            if ko - start <= now < ko - stop:
                out.append((m, kind, reminder_text(kind, m), None))
    return out


def record(con, channel: str, match_id: int, kind: str, status: str, ref: str | None, error: str | None = None) -> None:
    con.execute(
        """INSERT INTO notifications (match_id, kind, channel, scheduled_utc, sent_utc, status, external_ref, error)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?)
           ON CONFLICT(match_id, kind, channel) DO UPDATE SET
             sent_utc=excluded.sent_utc, status=excluded.status, error=excluded.error""",
        (match_id, kind, channel, utc_now(), utc_now() if status == "sent" else None, status, ref, error))
    con.commit()


class Channel:
    def __init__(self, name: str, label: str, limit: int, ready, sender):
        self.name, self.label, self.limit, self.ready, self.sender = name, label, limit, ready, sender


def channels(env: dict) -> list[Channel]:
    def kakao_sender():
        access = kakao.access_token(env)  # 실행당 한 번만 갱신
        return lambda text, link: kakao.send_memo(access, text, link=link)
    return [
        Channel("kakao_memo", "카카오", kakao.TEXT_LIMIT,
                bool(env.get("KAKAO_REFRESH_TOKEN") and env.get("KAKAO_REST_API_KEY")), kakao_sender),
        Channel("telegram", "텔레그램", telegram.TEXT_LIMIT, telegram.configured(env),
                lambda: (lambda text, link: telegram.send(env, text, link=link))),
    ]


def run_channel(con, ch: Channel, now: datetime, dry: bool) -> tuple[bool, bool]:
    """→ (DB 변경 여부, 실패 여부). 한 채널이 실패해도 다른 채널은 계속."""
    if not ch.ready:
        # 설정 안 한 채널은 '사용 안 함'으로 보고 조용히 건너뜀 (⚠ 로 시작하면 알림 이슈가 열림)
        print(f"{ch.label} 알림: 설정 없음 — 사용 안 함")
        return False, False
    todo = due_messages(con, now, ch.name, ch.limit)
    if not todo:
        print(f"{ch.label} 알림: 보낼 것 없음")
        return False, False
    changed = False
    try:
        send = None if dry else ch.sender()
        for m, kind, text, ref in todo:
            link = f"{kakao.SITE}#match/{m['id']}"
            if text is None:
                print(f"  - [{ch.label}] 건너뜀 {kind} {teams(m)} (이미 지난 경기)")
                if not dry:
                    record(con, ch.name, m["id"], kind, "skipped", ref)
                    changed = True
                continue
            print(f"  > [{ch.label}] {'(dry-run) ' if dry else ''}{kind} {teams(m)}\n    " + text.replace("\n", "\n    "))
            if dry:
                continue
            send(text, link)
            record(con, ch.name, m["id"], kind, "sent", ref)
            changed = True
        print(f"OK - {ch.label} 알림 {'점검' if dry else '발송'} {len(todo)}건")
        return changed, False
    except Exception as e:  # noqa: BLE001
        print(f"✗ {ch.label} 알림 실패: {str(e)[:200]}")
        return changed, True


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    dry = "--dry-run" in sys.argv
    env = load_env()
    con = connect()
    now = datetime.now(timezone.utc)
    changed = failed = False
    try:
        for ch in channels(env):
            c, f = run_channel(con, ch, now, dry)
            changed, failed = changed or c, failed or f
        return 1 if failed else 0
    finally:
        out = os.environ.get("GITHUB_OUTPUT")
        if out:
            with open(out, "a", encoding="utf-8") as f:
                f.write(f"changed={'true' if changed else 'false'}\n")


if __name__ == "__main__":
    sys.exit(main())
