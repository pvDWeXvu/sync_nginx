import html as html_lib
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
TG_BOT_TOKEN = "123456789:AAFxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx"
TG_CHAT_ID = "-1001234567890"
NODE_NAME = "默认节点"
DETECT_PROXY = ""  # 例如 "http://127.0.0.1:7890"；留空则直连或走系统环境变量
STATE_FILE = "/tmp/play_cn_state.json"

PLAY_STORE_URL = "https://play.google.com/"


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
        "accept": (
            "text/html,application/xhtml+xml,application/xml;q=0.9,"
            "image/avif,image/webp,image/apng,*/*;q=0.8,"
            "application/signed-exchange;v=b3;q=0.7"
        ),
        "accept-language": "en-US;q=0.9",
        "priority": "u=0, i",
        "sec-ch-ua": '"Chromium";v="131", "Not_A Brand";v="24", "Google Chrome";v="131"',
        "sec-ch-ua-mobile": "?0",
        "sec-ch-ua-platform": '"Windows"',
        "sec-fetch-dest": "document",
        "sec-fetch-mode": "navigate",
        "sec-fetch-site": "none",
        "sec-fetch-user": "?1",
        "upgrade-insecure-requests": "1",
        "user-agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/131.0.0.0 Safari/537.36"
        ),
    }
    req = urllib.request.Request(PLAY_STORE_URL, headers=headers)

    with opener.open(req, timeout=timeout) as resp:
        final_url = resp.geturl()
        raw_bytes = resp.read()
        page_html = raw_bytes.decode("utf-8", errors="replace")
        return final_url, page_html


def detect_play_store_region(page_html: str, final_url: str) -> dict:
    """提取 <div class="yVZQTb"> 地区文本，判断是否识别为中国大陆（China）。"""
    div_matches = re.findall(
        r'<div[^>]*class="[^"]*\byVZQTb\b[^"]*"[^>]*>([^<]+)',
        page_html,
    )
    cleaned_regions = [
        html_lib.unescape(item).strip()
        for item in div_matches
        if html_lib.unescape(item).strip()
    ]

    if cleaned_regions:
        region_text = cleaned_regions[0]
        is_cn = bool(re.search(r"\bchina\b|中国", region_text, re.IGNORECASE))
        return {
            "is_sent_to_china": is_cn,
            "region": region_text,
            "final_url": final_url,
            "source": "div.yVZQTb",
        }

    # 兜底检测：若 class 名发生变更，检查 URL gl= 参数
    parsed = urllib.parse.urlparse(final_url)
    qs = urllib.parse.parse_qs(parsed.query)
    gl_from_url = (qs.get("gl", [None])[0] or "").upper()
    if gl_from_url:
        return {
            "is_sent_to_china": gl_from_url == "CN",
            "region": gl_from_url,
            "final_url": final_url,
            "source": "url.gl",
        }

    return {
        "is_sent_to_china": False,
        "region": "UNKNOWN",
        "final_url": final_url,
        "source": "none",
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
        final_url, page_html = fetch_play_store_html(proxy=proxy)
        result = detect_play_store_region(page_html, final_url)
    except Exception as exc:
        print(f"[ERROR] 检测失败: {exc}", file=sys.stderr)
        sys.exit(1)

    now_str = datetime.now(timezone.utc).astimezone().strftime("%Y-%m-%d %H:%M:%S %Z")
    current_cn = bool(result["is_sent_to_china"])
    prev_state = load_state(state_file)

    new_state = {
        "is_sent_to_china": current_cn,
        "region": result["region"],
        "source": result["source"],
        "updated_at": now_str,
    }

    if prev_state is None:
        save_state(state_file, new_state)
        print(
            f"[INIT] 初始状态已记录: is_cn={current_cn}, "
            f"region={result['region']} (source={result['source']})"
        )
        return

    prev_cn = bool(prev_state.get("is_sent_to_china", False))
    save_state(state_file, new_state)

    if not prev_cn and current_cn:
        msg = (
            f"⚠️ IP 送中告警\n"
            f"节点: {node_name}\n"
            f"状态: 已检测到送中（Google Play 地区: {result['region']}）\n"
            f"时间: {now_str}"
        )
        send_telegram_message(bot_token, chat_id, msg)
        print(f"[NOTIFY] 已推送送中告警 ({now_str})")
    elif prev_cn and not current_cn:
        msg = (
            f"✅ IP 状态恢复\n"
            f"节点: {node_name}\n"
            f"状态: 已恢复非 China（当前地区: {result['region']}）\n"
            f"时间: {now_str}"
        )
        send_telegram_message(bot_token, chat_id, msg)
        print(f"[NOTIFY] 已推送恢复通知 ({now_str})")
    else:
        print(
            f"[OK] 状态未变化: is_cn={current_cn}, "
            f"region={result['region']} ({now_str})"
        )


if __name__ == "__main__":
    main()
