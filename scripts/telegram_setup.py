"""텔레그램 알림 최초 설정 도우미 (로컬에서 한 번 실행).

준비
  1) 텔레그램 @BotFather → /newbot → 봇 토큰 받기
  2) .env 에 TELEGRAM_BOT_TOKEN=<토큰> 저장
  3) 만든 봇과의 대화방을 열어 /start (또는 아무 메시지) 보내기

실행:  python scripts/telegram_setup.py
  → 봇 확인(getMe) → 최근 메시지에서 내 대화방 id 찾기 → .env 에 TELEGRAM_CHAT_ID 저장 → 시험 메시지 발송
토큰은 화면에 출력하지 않는다. chat id 는 Secrets 등록용으로 출력한다.
"""
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "etl"))
sys.path.insert(0, str(ROOT / "notify"))
from common import load_env  # noqa: E402
import telegram as tg  # noqa: E402


def save_env(key: str, value: str) -> None:
    path = ROOT / ".env"
    text = path.read_text(encoding="utf-8") if path.exists() else ""
    line = f"{key}={value}"
    if re.search(rf"^{key}=.*$", text, flags=re.M):
        text = re.sub(rf"^{key}=.*$", line, text, flags=re.M)
    else:
        text = text.rstrip("\n") + f"\n{line}\n"
    path.write_text(text, encoding="utf-8")


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    env = load_env()
    token = env.get("TELEGRAM_BOT_TOKEN")
    if not token:
        print("✗ .env 에 TELEGRAM_BOT_TOKEN 이 없습니다. @BotFather 에게 받은 토큰을 저장한 뒤 다시 실행하세요.")
        return 1
    me = tg.call(token, "getMe")
    print(f"봇 확인: @{me.get('username')} ({me.get('first_name')})")

    updates = tg.call(token, "getUpdates")
    chats = {}
    for u in updates:
        msg = u.get("message") or u.get("my_chat_member") or {}
        chat = msg.get("chat") or {}
        if chat.get("type") == "private":
            chats[chat["id"]] = chat.get("first_name") or chat.get("username") or ""
    if not chats:
        print(f"✗ 봇에게 온 메시지가 없습니다. 텔레그램에서 @{me.get('username')} 대화방을 열고 /start 를 보낸 뒤 다시 실행하세요.")
        return 1
    if len(chats) > 1:
        print("⚠ 여러 사람이 봇에게 메시지를 보냈습니다. 본인 대화방 id 를 골라 .env 에 직접 넣으세요:")
        for cid, name in chats.items():
            print(f"   {cid}  {name}")
        return 1
    chat_id = str(next(iter(chats)))
    save_env("TELEGRAM_CHAT_ID", chat_id)
    env["TELEGRAM_CHAT_ID"] = chat_id
    tg.send(env, "✅ 맨유 알림 봇 연결 완료\n앞으로 경기 리마인드·일정 변경·결과 요약이 이 대화방으로 옵니다.",
            button="사이트 열기")
    print("OK - 시험 메시지 발송 완료. .env 에 TELEGRAM_CHAT_ID 저장")
    print(f"GitHub Secrets 에 등록할 값:  TELEGRAM_CHAT_ID = {chat_id}   (TELEGRAM_BOT_TOKEN 은 .env 의 값)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
