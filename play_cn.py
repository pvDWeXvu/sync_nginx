import json
import os
import re
import sys
import urllib.parse
import urllib.request
from datetime import datetime, timezone


# ==========================================
# Telegram 与检测配置（直接修改此处即可）
# ==========================================
TG_BOT_TOKEN = "token"
TG_CHAT_ID = "id"
NODE_NAME = "默认节点"
DETECT_PROXY = ""  # 例如 "http://127.0.0.1:7890"；留空则直连或走系统环境变量
STATE_FILE = "/tmp/play_cn_state.json"

PLAY_STORE_URL = "https://play.google.com/store/apps"


def fetch_play_store_html(proxy: str | None = None, timeout: int = 12) -> tuple[str, str]:
    """请求 Google Play Store 首页，返回 (最终 URL, HTML 内容)。"""
    handlers = []
    if proxy:
        if proxy.lower().startswith("socks5"):
            try:
                import socks  # type: ignore
                from sockshandler import SocksiPyHandler  # type: ignore

                parsed_proxy = urllib.parse.urlparse(proxy)
                proxy_type = socks.SOCKS5
                rdns = proxy.lower().startswith("socks5h://")
                handlers.append(
                    SocksiPyHandler(
                        proxy_type,
                        parsed_proxy.hostname,
                        parsed_proxy.port or 1080,
                        username=parsed_proxy.username,
                        password=parsed_proxy.password,
                        rdns=rdns,
                    )
                )
            except ImportError as exc:
                raise RuntimeError(
                    "检测到 SOCKS5 代理，请先安装 pysocks 与 sockshandler: pip install pysocks sockshandler"
                ) from exc
        else:
            handlers.append(
                urllib.request.ProxyHandler({"http": proxy, "https": proxy})
            )

    opener = urllib.request.build_opener(*handlers)
    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Linux; Android 14; Pixel 8) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/128.0.0.0 Mobile Safari/537.36"
        ),
        "Accept-Language": "zh-CN,zh;q=0.9,en-US;q=0.8,en;q=0.7",
    }
    req = urllib.request.Request(PLAY_STORE_URL, headers=headers)

    with opener.open(req, timeout=timeout) as resp:
        final_url = resp.geturl()
        raw_bytes = resp.read()
        html = raw_bytes.decode("utf-8", errors="replace")
        return final_url, html


def detect_play_store_region(html: str, final_url: str) -> dict:
    """从最终 URL 与 HTML 中提取地区线索，判断是否识别为中国大陆（CN）。"""
    signals: list[str] = []

    parsed = urllib.parse.urlparse(final_url)
    qs = urllib.parse.parse_qs(parsed.query)
    gl_from_url = qs.get("gl", [None])[0]
    if gl_from_url:
        signals.append(f"url.gl={gl_from_url}")

    patterns = [
        r'["\']gl["\']\s*[,:]\s*["\']([A-Z]{2})["\']',
        r'countryCode["\']?\s*[:=]\s*["\']([A-Z]{2})["\']',
        r'region["\']?\s*[:=]\s*["\']([A-Z]{2})["\']',
        r'\bgl=([A-Z]{2})\b',
    ]
    matched_codes: list[str] = []
    for pat in patterns:
        for m in re.findall(pat, html):
            code = m.upper()
            if code not in matched_codes:
                matched_codes.append(code)
                signals.append(f"code:{code}")

    has_china_word = bool(
        re.search(
            r'["\']China["\']|地区[:：]\s*中国|Country[:：]\s*China',
            html,
            re.IGNORECASE,
        )
    )
    if has_china_word:
        signals.append("text:China")

    is_cn = (
        (gl_from_url and gl_from_url.upper() == "CN")
        or ("CN" in matched_codes)
        or (has_china_word and not matched_codes)
    )

    detected_region = (
        gl_from_url.upper()
        if gl_from_url
        else (matched_codes[0] if matched_codes else ("CN" if has_china_word else "UNKNOWN"))
    )

    return {
        "is_sent_to_china": is_cn,
        "region": detected_region,
        "final_url": final_url,
        "signals": signals,
    }


def send_telegram_message(bot_token: str, chat_id: str, text: str, timeout: int = 10) -> None:
    """通过 Telegram Bot API 发送文本消息。"""
    url = f"https://api.telegram.org/bot{bot_token}/sendMessage"
    payload = urllib.parse.urlencode(
        {
            "chat_id": chat_id,
            "text": text,
            "disable_web_page_preview": "true",
        }
    ).encode("utf-8")
    req = urllib.request.Request(url, data=payload, method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        body = resp.read().decode("utf-8", errors="replace")
        data = json.loads(body)
        if not data.get("ok"):
            raise RuntimeError(f"Telegram API 返回失败: {body}")


def load_state(state_file: str) -> dict | None:
    if not os.path.exists(state_file):
        return None
    with open(state_file, "r", encoding="utf-8") as f:
        return json.load(f)


def save_state(state_file: str, state: dict) -> None:
    parent = os.path.dirname(os.path.abspath(state_file))
    if parent:
        os.makedirs(parent, exist_ok=True)
    tmp_path = f"{state_file}.tmp"
    with open(tmp_path, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=2)
    os.replace(tmp_path, state_file)


def get_config_value(env_key: str, default_val: str) -> str:
    env_val = os.environ.get(env_key)
    if env_val is not None and env_val.strip() != "":
        return env_val.strip()
    return default_val.strip()


def main() -> None:
    bot_token = get_config_value("TG_BOT_TOKEN", TG_BOT_TOKEN)
    chat_id = get_config_value("TG_CHAT_ID", TG_CHAT_ID)
    node_name = get_config_value("NODE_NAME", NODE_NAME)
    proxy = get_config_value("DETECT_PROXY", DETECT_PROXY) or None
    state_file = get_config_value("STATE_FILE", STATE_FILE)

    if not bot_token or not chat_id or "你的" in bot_token or bot_token.startswith("123456789:AAFxxx"):
        print("[ERROR] 请先在脚本顶部的 TG_BOT_TOKEN 和 TG_CHAT_ID 中填入真实配置", file=sys.stderr)
        sys.exit(2)

    try:
        final_url, html = fetch_play_store_html(proxy=proxy)
        result = detect_play_store_region(html, final_url)
    except Exception as exc:
        print(f"[ERROR] 检测失败: {exc}", file=sys.stderr)
        sys.exit(1)

    now_str = datetime.now(timezone.utc).astimezone().strftime("%Y-%m-%d %H:%M:%S %Z")
    current_cn = bool(result["is_sent_to_china"])
    prev_state = load_state(state_file)

    new_state = {
        "is_sent_to_china": current_cn,
        "region": result["region"],
        "updated_at": now_str,
    }

    if prev_state is None:
        save_state(state_file, new_state)
        print(f"[INIT] 初始状态已记录: is_cn={current_cn}, region={result['region']}")
        return

    prev_cn = bool(prev_state.get("is_sent_to_china", False))
    save_state(state_file, new_state)

    if not prev_cn and current_cn:
        msg = (
            f"⚠️ IP 送中告警\n"
            f"节点: {node_name}\n"
            f"状态: 已检测到送中（Google Play 识别为 {result['region']}）\n"
            f"时间: {now_str}"
        )
        send_telegram_message(bot_token, chat_id, msg)
        print(f"[NOTIFY] 已推送送中告警 ({now_str})")
    elif prev_cn and not current_cn:
        msg = (
            f"✅ IP 状态恢复\n"
            f"节点: {node_name}\n"
            f"状态: 已恢复非 CN（当前识别地区: {result['region']}）\n"
            f"时间: {now_str}"
        )
        send_telegram_message(bot_token, chat_id, msg)
        print(f"[NOTIFY] 已推送恢复通知 ({now_str})")
    else:
        print(f"[OK] 状态未变化: is_cn={current_cn}, region={result['region']} ({now_str})")


if __name__ == "__main__":
    main()
