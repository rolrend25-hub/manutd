"""텔레그램 봇 알림 (Bot API, 무료). 카톡 '나와의 채팅' 대신 전용 대화방으로 받기 위함.

필요한 값 (.env 또는 GitHub Secrets)
  TELEGRAM_BOT_TOKEN  @BotFather 가 준 봇 토큰
  TELEGRAM_CHAT_ID    알림 받을 대화방 id (scripts/telegram_setup.py 로 확인)

토큰은 URL 경로에 들어가므로 오류 메시지에 URL 을 그대로 찍지 않는다.
"""
import json
import urllib.error
import urllib.request

API = "https://api.telegram.org"
SITE = "https://rolrend25-hub.github.io/manutd/"
TEXT_LIMIT = 4000  # Bot API 한도 4096


class TelegramError(RuntimeError):
    pass


def configured(env: dict) -> bool:
    return bool(env.get("TELEGRAM_BOT_TOKEN") and env.get("TELEGRAM_CHAT_ID"))


def call(token: str, method: str, body: dict | None = None) -> dict:
    req = urllib.request.Request(
        f"{API}/bot{token}/{method}", method="POST" if body is not None else "GET",
        data=json.dumps(body).encode() if body is not None else None,
        headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            res = json.loads(r.read().decode())
    except urllib.error.HTTPError as e:
        try:
            desc = json.loads(e.read().decode()).get("description", "")
        except Exception:  # noqa: BLE001
            desc = ""
        raise TelegramError(f"{method} HTTP {e.code} {desc}"[:200]) from None
    except urllib.error.URLError as e:
        raise TelegramError(f"{method} 연결 실패: {e.reason}"[:200]) from None
    if not res.get("ok"):
        raise TelegramError(f"{method} 실패: {res.get('description', '')}"[:200])
    return res["result"]


def send(env: dict, text: str, link: str = SITE, button: str = "경기 페이지") -> None:
    if len(text) > TEXT_LIMIT:
        text = text[: TEXT_LIMIT - 1] + "…"
    body = {"chat_id": env["TELEGRAM_CHAT_ID"], "text": text, "disable_web_page_preview": True}
    if link:
        body["reply_markup"] = {"inline_keyboard": [[{"text": button, "url": link}]]}
    call(env["TELEGRAM_BOT_TOKEN"], "sendMessage", body)
