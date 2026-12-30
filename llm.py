"""调用 DeepSeek 接口。每发一次请求（失败和重试也算）就记一条明细。"""
import contextlib
import http.client
import json
import os
import time
import urllib.error
import urllib.request
from datetime import datetime

from formula import load_object

LIMIT = 600  # 一次请求的总时限，秒
SILENCE = 120  # 多久收不到任何数据算断线，秒。思考内容和保活注释都算数据
DELAYS = (5, 20)  # 第 1、2 次重试前等几秒
MAX_TOKENS = 32768  # 思考也算在里面，给小了正文会是空的
EFFORT = "high"

REASONS = {
    400: "DeepSeek 不接受这次请求（400），可能是模型名写错了。请检查环境变量 DEEPSEEK_MODEL。",
    401: "DeepSeek 不认这个密钥（401）。请检查环境变量 DEEPSEEK_API_KEY，改好后重新启动程序。",
    402: "DeepSeek 账户余额不足（402）。充值后可以接着生成。",
    422: "DeepSeek 不接受这次请求的参数（422）。请检查环境变量 DEEPSEEK_MODEL。",
    429: "DeepSeek 说请求太频繁（429）。过一会儿可以接着生成。",
    500: "DeepSeek 服务器出错（500）。过一会儿可以接着生成。",
    503: "DeepSeek 服务器繁忙（503）。过一会儿可以接着生成。",
}


BROKEN = "和 DeepSeek 的连接中途断开，没有收完回复。请检查网络和代理（环境变量 HTTPS_PROXY），然后接着生成。"


class Stop(Exception):
    """接口现在用不了，后面的调用也不必发。内容是给用户看的说明。"""


class BadReply(Exception):
    """重试之后，模型仍然没有给出能用的内容。"""


class Trouble(Exception):
    """一次请求失败，参数是 (说明, 值不值得重试)。usage_unknown 表示可能已经计费，但拿不到用量。"""

    def __init__(self, message, worth_retrying, usage_unknown=False):
        super().__init__(message, worth_retrying)
        self.usage_unknown = usage_unknown


def api_key():
    return os.environ.get("DEEPSEEK_API_KEY", "").strip()


def model_name():
    return os.environ.get("DEEPSEEK_MODEL", "").strip() or "deepseek-flash"


@contextlib.contextmanager
def connect(path, body=None):
    """发一次请求，给出响应。连接、状态码和读取时的错误都换成 Trouble。"""
    base = os.environ.get("DEEPSEEK_BASE_URL", "").strip() or "https://api.deepseek.com"
    data = None if body is None else json.dumps(body, ensure_ascii=False).encode("utf-8")
    # 异常的原文和上游的错误正文都可能带着密钥，一律换成自己的说明，原文不往外传
    try:
        message = urllib.request.Request(base.rstrip("/") + path, data, {"Content-Type": "application/json"})
        # 万一被重定向到别的网站，这个头不会跟过去
        message.add_unredirected_header("Authorization", f"Bearer {api_key()}")
        with urllib.request.urlopen(message, timeout=SILENCE) as response:
            yield response
    except urllib.error.HTTPError as error:
        error.close()
        reason = REASONS.get(error.code, f"DeepSeek 返回了错误（{error.code}）。")
        raise Trouble(reason, error.code == 429 or error.code >= 500) from None
    except urllib.error.URLError:
        # urllib 只在请求还没发完时用 URLError，这时不会计费
        raise Trouble("连不上 DeepSeek。请检查网络和代理（环境变量 HTTPS_PROXY），然后接着生成。", True) from None
    except (OSError, http.client.HTTPException):
        raise Trouble(BROKEN, True, usage_unknown=True) from None
    except ValueError:
        raise Trouble("环境变量 DEEPSEEK_API_KEY 或 DEEPSEEK_BASE_URL 的格式不对。", False) from None


def lines_of(response):
    """逐行给出响应内容。按字节攒够一行再给，一次读到的数据可能在一行或一个汉字中间断开。"""
    start = time.monotonic()
    rest = b""
    while chunk := response.read1(65536):
        # 只要有数据，timeout 就会重新计时，总时限要自己算。超时的请求多半已经计费，不自动重发
        if time.monotonic() - start > LIMIT:
            raise Trouble(f"等了 {LIMIT / 60:g} 分钟 DeepSeek 还没有回复完，已经停下。可以接着生成。", False, usage_unknown=True)
        *lines, rest = (rest + chunk).split(b"\n")
        yield from lines


def stream(body, reply):
    """流式请求，边收边填 reply 的 content、finish_reason 和 usage，中途断开时已收到的部分还在。

    用流式是因为模型要先思考几十秒，普通请求在这段时间里没有数据，代理会把连接断开。
    """
    body = {**body, "stream": True, "stream_options": {"include_usage": True}}
    with connect("/chat/completions", body) as response:
        for line in lines_of(response):
            # 空行和冒号开头的保活注释都不用管
            if not line.startswith(b"data:"):
                continue
            data = line[5:].strip()
            if data == b"[DONE]":
                return
            chunk = parse_object(data) or {}
            reply["usage"] = chunk.get("usage") or reply["usage"]
            for choice in chunk.get("choices") or []:
                # 思考内容在 delta.reasoning_content 里，不保存
                reply["content"] += (choice.get("delta") or {}).get("content") or ""
                reply["finish_reason"] = choice.get("finish_reason") or reply["finish_reason"]
    raise Trouble(BROKEN, True, usage_unknown=True)


def balance():
    """账户余额，人民币。"""
    try:
        with connect("/user/balance") as response:
            infos = (parse_object(response.read()) or {}).get("balance_infos")
    except Trouble as trouble:
        raise Stop(trouble.args[0]) from None
    if not infos:
        raise Stop("DeepSeek 没有返回余额。")
    return infos[0]["total_balance"]


def parse_object(text):
    try:
        value = json.loads(text)
    except ValueError:
        return None
    return value if isinstance(value, dict) else None


class Client:
    def __init__(self, log):
        self.log = log
        self.model = model_name()

    def ask(self, purpose, section, system, user, problems=()):
        """要一个 JSON 对象。空白、被截断、不是 JSON 和临时故障加在一起最多重试 2 次。

        problems 是上一稿不合格的地方，只写进明细。
        """
        max_tokens = MAX_TOKENS
        for attempt in range(1 + len(DELAYS)):
            body = {
                "model": self.model,
                "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
                "thinking": {"type": "enabled"},
                "reasoning_effort": EFFORT,
                "response_format": {"type": "json_object"},
                "max_tokens": max_tokens,
            }
            entry = {
                "time": datetime.now().isoformat(timespec="seconds"),
                "purpose": purpose,
                "section": section,
                "model": self.model,
                "retry": attempt,
                **({"problems": problems} if problems else {}),
            }
            start = time.monotonic()
            reply, trouble = {"content": "", "finish_reason": None, "usage": None}, None
            try:
                stream(body, reply)
            except Trouble as error:
                trouble = error
            content, usage = reply["content"], reply["usage"] or {}
            entry.update(
                ended=datetime.now().isoformat(timespec="seconds"),
                seconds=round(time.monotonic() - start, 1),
                finish_reason=reply["finish_reason"],
                error=trouble and trouble.args[0],
                tokens={
                    "hit": usage.get("prompt_cache_hit_tokens") or 0,
                    "miss": usage.get("prompt_cache_miss_tokens") or 0,
                    "output": usage.get("completion_tokens") or 0,
                    "reasoning": (usage.get("completion_tokens_details") or {}).get("reasoning_tokens") or 0,
                },
                usage_unknown=not usage and (trouble is None or trouble.usage_unknown),
                content=content,
            )
            result = None if trouble or entry["finish_reason"] == "length" else load_object(content)
            if trouble is None and result is None:
                entry["error"] = "正文被截断" if entry["finish_reason"] == "length" else "正文是空白或不是 JSON"
            self.log(entry)
            if result is not None:
                return result
            if trouble is None:
                if entry["finish_reason"] == "length":
                    max_tokens *= 2
                continue
            message, worth_retrying = trouble.args
            if not worth_retrying or attempt == len(DELAYS):
                raise Stop(message)
            time.sleep(DELAYS[attempt])
        raise BadReply(f"模型 {1 + len(DELAYS)} 次都没有返回完整的内容")
