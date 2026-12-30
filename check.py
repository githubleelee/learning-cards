import argparse
import contextlib
import itertools
import json
import os
import re
import secrets
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import generate
import llm
import material
from app import DATA
from formula import visible_length
from store import Store
from topics import Topic

ROOT = Path(__file__).resolve().parent
WEB = [ROOT / "web" / name for name in ("index.html", "app.js", "style.css")]
KATEX = [ROOT / "web" / "katex" / name for name in ("katex.min.js", "katex.min.css")]
# 本机请求不能走系统代理
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def status(url):
    with OPENER.open(url, timeout=1) as response:
        return response.status


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def wait_for_home(process, url, start):
    while time.monotonic() - start < 5:
        if process.poll() is not None:
            raise RuntimeError(f"程序提前退出，退出码 {process.returncode}")
        try:
            if status(url) == 200:
                return time.monotonic() - start
        except OSError:
            pass
        time.sleep(0.05)
    raise RuntimeError("5 秒内首页没有返回 200")


def child_env():
    env = {key: value for key, value in os.environ.items() if key != "PYTHONPATH"}
    env["PYTHONIOENCODING"] = "utf-8"
    return env


@contextlib.contextmanager
def app_server(options, interpreter_args=("-S",), env=None, show_output=True):
    """启动程序，给出 (网址, 首页返回 200 用的秒数, 程序输出文件)。出错时把程序输出带进异常，结束时关掉。"""
    port = free_port()
    base = f"http://127.0.0.1:{port}"
    env = env or child_env()
    command = [sys.executable, *interpreter_args, "app.py", *options, "--port", str(port)]
    # 输出写进临时文件而不是管道，管道写满会卡住子进程
    with tempfile.TemporaryFile() as log:
        start = time.monotonic()
        process = subprocess.Popen(command, cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT)
        try:
            yield base, wait_for_home(process, base + "/", start), log
            if process.poll() is not None:
                raise RuntimeError(f"程序中途退出，退出码 {process.returncode}")
        except Exception as error:
            process.kill()
            process.wait()
            if not show_output:
                raise
            log.seek(0)
            output = log.read().decode("utf-8", "replace").strip() or "（无）"
            raise RuntimeError(f"{error}；程序输出：{output}") from error
        finally:
            process.kill()
            process.wait()


@contextlib.contextmanager
def demo_server(interpreter_args=("-S",), env=None):
    with app_server(["--demo"], interpreter_args, env) as (base, seconds, _):
        yield base, seconds


def check_python_only():
    with demo_server() as (base, seconds):
        for path in ("/app.js", "/style.css", "/api/home"):
            if status(base + path) != 200:
                raise RuntimeError(f"{path} 没有返回 200")
    return f"python -S 启动后 {seconds:.2f} 秒首页返回 200，/app.js、/style.css、/api/home 也返回 200"


def call(base, path, body=None):
    """带 body 就是 POST，返回解析好的 JSON。"""
    data = None if body is None else json.dumps(body).encode("utf-8")
    request = urllib.request.Request(base + path, data, {"Content-Type": "application/json"})
    with OPENER.open(request, timeout=5) as response:
        return json.load(response)


def expect(what, got, wanted):
    if got != wanted:
        raise RuntimeError(f"{what}：期望 {wanted}，得到 {got}")


def demo_data():
    return json.loads(DATA.read_text(encoding="utf-8"))


def demo_families(data):
    """[(章-族, 族)]，按大纲顺序。"""
    return [(f"{i}-{j}", f) for i, chapter in enumerate(data["chapters"]) for j, f in enumerate(chapter["families"])]


def questions_in(family):
    """节内检验卡和练习专用题。"""
    return [card for card in family.get("cards", []) if card["type"] == "check"] + family.get("practice", [])


def check_demo_data():
    """第 3 项。数量按数据文件数，初始状态按刚启动的程序看。"""
    data = demo_data()
    expect("数据文件的 placeholder", data["placeholder"], False)
    families = [family for _, family in demo_families(data)]
    counts = [
        ("章节", len(data["chapters"]), 3),
        ("族", len(families), 6),
        ("卡片", sum(len(family.get("cards", [])) for family in families), 24),
        ("选择题", sum(len(questions_in(family)) for family in families), 24),
    ]
    expect("数量不够的项", [f"{name}只有 {got}，至少 {least}" for name, got, least in counts if got < least], [])

    with demo_server() as (base, _):
        home = call(base, "/api/home")
        expect("新启动时首页的练习入口和续学", (home["practice"], home["next"]["started"]), (None, False))
        expect("新启动时的错题本", call(base, "/api/wrong"), {"chapters": []})
        rows = [r for t in call(base, "/api/outline")["topics"] for c in t["chapters"] for r in c["families"]]
        expect("新启动时接触过的节", [r["family"] for r in rows if r["state"] != "untouched"], [])
        for row in rows:
            section = call(base, f"/api/section?family={row['family']}")
            answered = [card["id"] for card in section["cards"] if card.get("picked") is not None]
            expect(f"节 {row['family']} 新启动时停的位置和已答的卡", (section["card"], answered), (0, []))
    total = "，".join(f"{name} {got}" for name, got, _ in counts)
    return f"{total}；新启动时首页没有练习、错题本为空、大纲全部未接触、{len(rows)} 节都停在第 0 张"


def check_section_size():
    """第 4 项。"""
    families = demo_families(demo_data())
    problems = [f"{key} {problem}" for key, family in families for problem in size_problems(family)]
    if problems:
        raise RuntimeError("；".join(problems))
    return f"{len(families)} 节都是 3–5 张，单张正文不超过 300 字，整节不超过 1200 字（按显示出来的字算）"


def check_interruption():
    """第 5 项。每次“重新打开”都重新请求首页和内容，不沿用上一次的返回。"""
    positions = 0
    saved = {}  # (节编号或组号, 题目编号) -> 选的下标
    with demo_server() as (base, _):
        families = family_keys(base)

        def reopen_section(family, at):
            nonlocal positions
            home = call(base, "/api/home")["next"]
            section = call(base, f"/api/section?family={family}")
            expect(f"节 {family} 再进入时首页指向", (home["family"], home["card"]), (family, at))
            expect(f"节 {family} 再进入时停在", section["card"], at)
            positions += 1
            return section["cards"]

        for family in families:
            total = len(call(base, f"/api/section?family={family}")["cards"])
            for at in range(total):
                call(base, "/api/progress", {"family": family, "card": at})
                card = reopen_section(family, at)[at]
                if card["type"] != "check":
                    continue
                expect(f"卡 {card['id']} 答题前的 picked", card["picked"], None)
                picked = at % len(card["options"])
                call(base, "/api/answer", {"card": card["id"], "picked": picked})
                saved[family, card["id"]] = picked
                expect(f"卡 {card['id']} 答题后的 picked", reopen_section(family, at)[at]["picked"], picked)

        group = call(base, "/api/practice", {})
        number, keys = group["practice"], [q["id"] for q in group["questions"]]

        def reopen_practice(at):
            nonlocal positions
            home = call(base, "/api/home")["practice"]
            again = call(base, "/api/practice")
            expect(f"练习第 {at + 1} 题再进入时首页显示", (home["at"], home["total"]), (at, len(keys)))
            expect(f"练习第 {at + 1} 题再进入时停在", again["at"], at)
            expect("再进入后这一组的题", [q["id"] for q in again["questions"]], keys)
            positions += 1
            return again["questions"]

        for at, key in enumerate(keys):
            call(base, "/api/progress", {"practice": number, "card": at})
            expect(f"题 {key} 答题前的 picked", reopen_practice(at)[at]["picked"], None)
            picked = (at + 1) % 4
            call(base, "/api/answer", {"card": key, "picked": picked, "practice": number})
            saved[number, key] = picked
            expect(f"题 {key} 答题后的 picked", reopen_practice(at)[at]["picked"], picked)

        stored = {}
        for family in families:
            for card in call(base, f"/api/section?family={family}")["cards"]:
                if card["type"] == "check":
                    stored[family, card["id"]] = card["picked"]
        for question in call(base, "/api/practice")["questions"]:
            stored[number, question["id"]] = question["picked"]
        lost = [key for key, picked in saved.items() if stored.get(key) != picked]
        if lost:
            raise RuntimeError(f"最后重读时丢了或变了 {len(lost)} 条作答：{lost}")
    return f"核对位置 {positions} 次全部一致，已保存作答 {len(saved)} 条丢失 0 条（通过接口模拟退出和重新打开）"


def check_practice():
    """第 6 项。学完 1、2、3 节后各抽 20 组。"""
    rounds = 20
    drawn = 0
    learned = set()
    with demo_server() as (base, _):
        try:
            call(base, "/api/practice", {})
        except urllib.error.HTTPError as error:
            expect("没学过任何概念时出题的状态码", error.code, 400)
        else:
            raise RuntimeError("没学过任何概念时也出了题")

        families = family_keys(base)[:3]
        expect("要学的节数", len(families), 3)
        for studied, family in enumerate(families, 1):
            for card in call(base, f"/api/section?family={family}")["cards"]:
                if card["type"] == "check":
                    call(base, "/api/answer", {"card": card["id"], "picked": card["answer"]})
                    learned.add(card["concept"])
            call(base, "/api/progress", {"family": family, "done": True})
            for _ in range(rounds):
                questions = call(base, "/api/practice", {})["questions"]
                drawn += 1
                keys = [q["id"] for q in questions]
                where = f"学完 {studied} 节后的一组 {keys}"
                expect(f"{where} 重复题数", len(keys) - len(set(keys)), 0)
                expect(f"{where} 来自未学概念的题", [q["id"] for q in questions if q["concept"] not in learned], [])
                if studied == len(families):
                    expect(f"{where} 题数", len(keys), 5)
    return f"没学过时拒绝出题；共抽 {drawn} 组，重复 0 道，来自未学概念 0 道，学完 {len(families)} 节后每组 5 道"


# 注入到子进程里：先装上审计钩子，再运行后面给的脚本。连本机以外的地址就记一笔并抛异常
GUARD = """
import runpy, sys
log = sys.argv[1]

def hook(event, args):
    if event in ("socket.connect", "socket.sendto"):
        host = args[1][0] if isinstance(args[1], tuple) else args[1]
    elif event in ("socket.getaddrinfo", "socket.gethostbyname"):
        host = args[0]
    else:
        return
    if isinstance(host, bytes):
        host = host.decode()
    if host is None or host in ("localhost", "::1") or str(host).startswith("127."):
        return
    with open(log, "a", encoding="utf-8") as out:
        out.write(f"{event} {host}\\n")
    raise RuntimeError("check.py 拦下了对外连接")

sys.addaudithook(hook)
sys.argv = sys.argv[2:]
runpy.run_path(sys.argv[0], run_name="__main__")
"""

# 网页里引用外部地址的几种写法
EXTERNAL = [
    r"(?:https?|wss?)://",
    r"""\b(?:src|href)\s*=\s*["'`]?\s*//""",
    r"""url\(\s*["']?\s*//""",
    r"""@import\s+(?:url\(\s*)?["']?\s*//""",
    r"""\bimport\s*(?:\(\s*|[^'"\n;]*?\bfrom\s*)?["'`]//""",
]
# KaTeX 创建 SVG 和 MathML 元素时用的命名空间，只是名字，浏览器不会去请求。只放行完整写成这两个字符串的
NAMESPACES = re.compile(r"""(["'])http://www\.w3\.org/(?:2000/svg|1998/Math/MathML)\1""")


def external_addresses():
    found = []
    for path in [*WEB, *KATEX]:
        text = path.read_text(encoding="utf-8")
        if path in KATEX:
            text = NAMESPACES.sub("", text)
        found += [f"{path.name}：{match[0]}" for pattern in EXTERNAL for match in re.finditer(pattern, text)]
    return found


def linked_addresses(base):
    """首页引用的脚本和样式，加上 KaTeX 样式里的第一个字体，都换成完整地址。"""
    with OPENER.open(base + "/", timeout=5) as response:
        page = response.read().decode("utf-8")
    links = re.findall(r'<(?:script src|link rel="stylesheet" href)="([^"]+)"', page)
    style = next(link for link in links if link.endswith("katex.min.css"))
    with OPENER.open(base + style, timeout=5) as response:
        font = re.search(r"url\(([^)]+\.woff2)\)", response.read().decode("utf-8"))[1]
    return [*links, urllib.parse.urljoin(style, font)]


def read_log(path):
    return path.read_text(encoding="utf-8").splitlines() if path.exists() else []


def family_keys(base):
    return [f["family"] for t in call(base, "/api/outline")["topics"] for c in t["chapters"] for f in c["families"]]


def answer_checks(base, family, wrong=()):
    """答完这一节的检验卡，wrong 里的卡故意答错。返回 {卡: 选的下标}。"""
    picked = {}
    for card in call(base, f"/api/section?family={family}")["cards"]:
        if card["type"] == "check":
            picked[card["id"]] = (card["answer"] + (card["id"] in wrong)) % len(card["options"])
            call(base, "/api/answer", {"card": card["id"], "picked": picked[card["id"]]})
    return picked


def wrong_questions(base):
    return [q for c in call(base, "/api/wrong")["chapters"] for q in c["questions"]]


def check_offline():
    """第 2 项。去掉密钥、拦截对外连接后走完一遍，再扫网页里的外部地址。"""
    env = {
        key: value
        for key, value in child_env().items()
        if not key.upper().endswith(("_API_KEY", "_PROXY"))
    }
    # 系统代理多半开在本机回环上，流量经它出去钩子看不出来。把代理指到测试地址，走代理的请求就会被记下
    env["HTTP_PROXY"] = env["HTTPS_PROXY"] = "http://192.0.2.1:9"
    with tempfile.TemporaryDirectory() as folder:
        # 先证明钩子有效：同样注入后故意连一次保留的测试地址
        probe, probe_log = Path(folder, "probe.py"), Path(folder, "probe.log")
        probe.write_text("import socket\ns = socket.socket()\ns.settimeout(1)\ns.connect(('192.0.2.1', 9))\n", encoding="utf-8")
        command = [sys.executable, "-S", "-c", GUARD, str(probe_log), str(probe)]
        subprocess.run(command, env=env, capture_output=True, timeout=10)
        expect("故意连 192.0.2.1 时拦截记下的内容", read_log(probe_log), ["socket.connect 192.0.2.1"])

        log = Path(folder, "outbound.log")
        try:
            with demo_server(("-S", "-c", GUARD, str(log)), env) as (base, _):
                links = linked_addresses(base)
                expect("首页引用的脚本和样式数（含 KaTeX 的字体）", len(links), 5)
                for link in links:
                    expect(f"{link} 的状态码", status(base + link), 200)
                family = family_keys(base)[0]
                checks = [c["id"] for c in call(base, f"/api/section?family={family}")["cards"] if c["type"] == "check"]
                answer_checks(base, family, wrong=checks[:1])
                call(base, "/api/progress", {"family": family, "done": True})
                group = call(base, "/api/practice", {})
                for question in group["questions"]:
                    body = {"card": question["id"], "picked": question["answer"], "practice": group["practice"]}
                    call(base, "/api/answer", body)
                call(base, "/api/progress", {"practice": group["practice"], "done": True})
                redo = wrong_questions(base)[0]
                call(base, "/api/answer", {"card": redo["id"], "picked": redo["answer"], "redo": "check"})
                expect("重练后这道题的 corrected", wrong_questions(base)[0]["corrected"], True)
        finally:
            # 连接被拦下后流程多半也走不通，以连接记录为准
            attempts = read_log(log)
            if attempts:
                raise RuntimeError(f"对外连接 {len(attempts)} 次：{'；'.join(attempts[:3])}")

    found = external_addresses()
    if found:
        raise RuntimeError(f"网页文件里有外部地址 {len(found)} 处：{'；'.join(found[:3])}")
    return (
        "去掉密钥后走完学一节、练一组、看错题本、重练，对外连接 0 次（拦截已用 192.0.2.1 确认有效）；"
        "公式库的脚本、样式和字体都由本机提供；网页文件和公式库里外部地址 0 个（两个 w3.org 命名空间名称不算）"
    )


def expected_questions():
    """直接从数据文件推出每道题应有的内容和讲解卡。"""
    data = demo_data()
    expected = {}
    for i, chapter in enumerate(data["chapters"]):
        for j, family in enumerate(chapter["families"]):
            checks = {f"0-{i}-{j}-{k}": c for k, c in enumerate(family["cards"]) if c["type"] == "check"}
            practice = {f"0-{i}-{j}-p{k}": q for k, q in enumerate(family["practice"])}
            for key, question in {**checks, **practice}.items():
                explain = next(c for c in family["cards"] if c["type"] == "explain" and c["concept"] == question["concept"])
                fields = ("concept", "question", "options", "answer", "explanation")
                expected[key] = {
                    "id": key,
                    **{f: question[f] for f in fields},
                    "explain": {f: explain[f] for f in ("type", "concept", "title", "body", "image") if f in explain},
                }
    return expected


def check_wrong_book():
    """第 7 项。"""
    expected = expected_questions()
    with demo_server() as (base, _):
        expect("新启动时的错题本", call(base, "/api/wrong"), {"chapters": []})
        first, second = family_keys(base)[:2]
        answer_checks(base, first)
        expect("一节全答对后的错题本", call(base, "/api/wrong"), {"chapters": []})

        chosen = {}
        group = call(base, "/api/practice", {})
        for number, question in enumerate(group["questions"]):
            picked = (question["answer"] + (number == 0)) % len(question["options"])
            call(base, "/api/answer", {"card": question["id"], "picked": picked, "practice": group["practice"]})
            if number == 0:
                chosen[question["id"]] = picked
        checks = [c["id"] for c in call(base, f"/api/section?family={second}")["cards"] if c["type"] == "check"]
        chosen[checks[0]] = answer_checks(base, second, wrong=checks[:1])[checks[0]]

        def compare(corrected):
            book = wrong_questions(base)
            expect("错题本里的题", sorted(q["id"] for q in book), sorted(chosen))
            for question in book:
                key = question["id"]
                wanted = {**expected[key], "picked": chosen[key], "corrected": corrected}
                for field in sorted(set(wanted) | set(question)):
                    expect(f"题 {key} 的 {field}", question.get(field), wanted.get(field))

        compare(False)
        for key in chosen:
            call(base, "/api/answer", {"card": key, "picked": expected[key]["answer"], "redo": f"check-{key}"})
        compare(True)
    return (
        "新启动时为空，一节全答对后仍为空；练习和节内各故意答错 1 道，正好收进这 2 道，"
        "题目、选项、正确答案、解析、所选项、讲解卡与数据文件一致；重练答对后仍能查到，均为 corrected"
    )


# 首页和错题本接口允许出现的全部字段，多一个少一个都算不通过
HOME_FIELDS = {
    "placeholder", "state", "topic", "next", "next.family", "next.chapter", "next.title", "next.card", "next.total",
    "next.started", "practice", "practice.at", "practice.total",
}
WRONG_FIELDS = {"chapters", "chapters.title", "chapters.questions"} | {
    f"chapters.questions.{name}"
    for name in ("id", "concept", "question", "options", "answer", "explanation", "picked", "corrected", "explain",
                 "explain.type", "explain.concept", "explain.title", "explain.body")
}
# 讲解卡有图时才有
WRONG_OPTIONAL = {"chapters.questions.explain.image" + name for name in ("", ".file", ".alt", ".note")}


def field_names(value, prefix=""):
    if isinstance(value, list):
        return set().union(*[field_names(item, prefix) for item in value])
    if not isinstance(value, dict):
        return set()
    names = set()
    for key, item in value.items():
        names |= {prefix + key} | field_names(item, f"{prefix}{key}.")
    return names


def home_after_studying(mistakes):
    """新开一个程序，按同样的步骤学两节；mistakes 决定是全答对还是各答错一道。返回 (作答前, 作答后, 错题本)。"""
    with demo_server() as (base, _):
        before = call(base, "/api/home")
        for family in family_keys(base)[:2]:
            checks = [c["id"] for c in call(base, f"/api/section?family={family}")["cards"] if c["type"] == "check"]
            answer_checks(base, family, wrong=checks[:1] if mistakes else ())
            call(base, "/api/progress", {"family": family, "done": True})
        return before, call(base, "/api/home"), call(base, "/api/wrong")


def check_no_pressure():
    """第 8 项。页面是否显示总数按源码和接口检查。"""
    sources = {path.name: path.read_text(encoding="utf-8") for path in [*WEB, *ROOT.glob("*.py")] if path.name != "check.py"}
    words = [f"{name}：{word}" for name, text in sources.items() for word in ("待复习", "还剩", "未清", "打卡") if word in text]
    expect("出现的催促用语", words, [])

    before, after, book = home_after_studying(mistakes=True)
    _, clean, empty = home_after_studying(mistakes=False)
    expect("造出的错题数", sum(len(c["questions"]) for c in book["chapters"]), 2)
    expect("全答对时的错题本", empty, {"chapters": []})
    fields = (
        ("/api/home", field_names(after), HOME_FIELDS, set()),
        ("/api/wrong", field_names(book), WRONG_FIELDS, WRONG_OPTIONAL),
    )
    for name, got, wanted, optional in fields:
        expect(f"{name} 多出的字段", sorted(got - wanted - optional), [])
        expect(f"{name} 缺少的字段", sorted(wanted - got), [])

    def fixed(home):
        return {key: value for key, value in home.items() if key not in ("next", "practice")}

    expect("有错题前后首页的其余内容", fixed(after), fixed(before))
    expect("有错题和没有错题（步骤相同）的首页返回", after, clean)

    block = re.search(r"// 错题本开始(.*?)// 错题本结束", sources["app.js"], re.S)
    if not block:
        raise RuntimeError("app.js 里找不到“错题本开始”“错题本结束”两行注释")
    # 开始那一行注释本身不算
    body = block.group(1).split("\n", 1)[1]
    expect("错题本代码里的计数写法", sorted(set(re.findall(r"length|size|count|reduce", body, re.I))), [])
    for screen in ("wrong", "detail"):
        section = re.search(rf'<section class="screen" id="{screen}".*?</section>', sources["index.html"], re.S)
        if not section:
            raise RuntimeError(f"index.html 里找不到画面 {screen}")
        if re.search(r"<ol\b", section.group(0)):
            raise RuntimeError(f"index.html 的画面 {screen} 里用了 ol")
    if "counter" in sources["style.css"]:
        raise RuntimeError("style.css 里有 counter")

    notify = r"Notification|PushManager|serviceWorker|setAppBadge|document\s*\.\s*title\s*=(?!=)"
    calls = [f"{path.name}：{found}" for path in WEB for found in re.findall(notify, sources[path.name])]
    expect("浏览器通知或改标题", calls, [])
    return "催促用语 0 处；首页和错题本接口字段与允许清单一致，有无错题首页返回相同；页面是否显示总数按源码和接口检查，未发现计数写法；通知与改标题 0 处"


def replayed(records):
    """把 (时间戳, 是否答对) 按给定顺序写进一个新库，读回推算结果。"""
    store = Store(":memory:")
    for ts, correct in records:
        store.answer(f"card-{ts}", "概念", 0, correct, ts=ts)
    return store.mastery()["概念"]


def check_mastery():
    day = 86400
    noon = datetime(2026, 3, 2, 12).timestamp()
    two_days = [(noon, True), (noon + day, True)]
    cases = [
        ("同一天答对 3 次", [(noon, True), (noon + 60, True), (noon + 120, True)], "learning"),
        ("两个不同日子各答对一次", two_days, "mastered"),
        ("已掌握后答错", two_days + [(noon + 2 * day, False)], "shaky"),
    ]
    for number, (name, records, expected) in enumerate(cases, 1):
        state = replayed(records)[0]
        if state != expected:
            raise RuntimeError(f"用例 {number}（{name}）：期望 {expected}，得到 {state}")

    mixed = [
        (noon, True),
        (noon + 60, False),
        (noon + day, True),
        (noon + 2 * day, True),
        (noon + 4 * day, False),
        (noon + 5 * day, True),
    ]
    expected = replayed(mixed)
    orders = list(itertools.permutations(mixed))
    for order in orders:
        result = replayed(order)
        if result != expected:
            raise RuntimeError(f"用例 4（打乱写入顺序）：期望 {expected}，得到 {result}，写入顺序 {order}")
    return f"4 个用例全过，第 4 个用例试了 {len(orders)} 种写入顺序"


# 假模型的内容：一章两节，每节一个概念。正确选项都以“正确”开头，解题时就认这个
FAKE_TEXT = "队列先进先出，先来的先处理。\n栈后进先出，后来的先处理。\n"


def fake_question(name, number):
    return {
        "question": f"关于{name}，第 {number} 个问题的答案是哪一个？",
        "solution": f"解题过程{number}",
        "options": [f"正确的说法{number}", f"错误的说法甲{number}", f"错误的说法乙{number}", f"错误的说法丙{number}"],
        "answer": 0,
        "explanation": f"解析{name}{number}",
        "pages": [1],
    }


def fake_reply(purpose, user):
    """照提示词要求的格式回一个对象。"""
    if purpose == "outline":
        families = [{"title": f"认识{name}", "pages": [1], "concepts": [name]} for name in ("队列", "栈")]
        return {"topic": "测试主题", "chapters": [{"title": "数据结构", "families": families}]}
    if purpose == "verify":
        options = json.loads(user.split("\n", 1)[1])["options"]
        right = next(i for i, option in enumerate(options) if option.startswith("正确"))
        return {"working": "略", "verdict": "one", "answer": right}
    name = json.loads(user.split("\n")[1])["concepts"][0]
    card = {"title": f"什么是{name}", "body": f"{name}的定义。\n\n{name}的例子。", "pages": [1]}
    questions = [fake_question(name, number) for number in (1, 2, 3)]
    return {"concepts": [{"name": name, "explain": card, "extend": card, "questions": questions}], "summary": ["一", "二", "三"]}


class FakeDeepSeek(ThreadingHTTPServer):
    """本机假接口，和真的一样用流式回复。记下收到的密钥；fail_with 不为空时返回这个错误码，正文里故意带上完整密钥。"""

    daemon_threads = True

    def __init__(self):
        super().__init__(("127.0.0.1", 0), FakeHandler)
        self.seen = []
        self.fail_with = None
        threading.Thread(target=self.serve_forever, daemon=True).start()

    def __exit__(self, *args):
        self.shutdown()
        super().__exit__(*args)


class FakeHandler(BaseHTTPRequestHandler):
    def do_POST(self):
        key = self.headers.get("Authorization", "").removeprefix("Bearer ")
        self.server.seen.append((self.path, key))
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if self.server.fail_with:
            return self.send(self.server.fail_with, {"error": {"message": f"Your api key: {key} is invalid"}})
        system, user = (message["content"] for message in body["messages"])
        purposes = {generate.OUTLINE_SYSTEM: "outline", generate.VERIFY_SYSTEM: "verify", generate.SECTION_SYSTEM: "write"}
        content = json.dumps(fake_reply(purposes[system], user), ensure_ascii=False)
        # 思考内容里也带上密钥：它不该被保存
        deltas = [{"reasoning_content": f"思考 {key}"}, {"content": content[:20]}, {"content": content[20:]}]
        chunks = [{"choices": [{"delta": delta, "finish_reason": None}], "usage": None} for delta in deltas]
        chunks.append({"choices": [{"delta": {}, "finish_reason": "stop"}], "usage": None})
        usage = {"prompt_cache_hit_tokens": 1, "prompt_cache_miss_tokens": 2, "completion_tokens": 3}
        chunks.append({"choices": [], "usage": usage})
        self.send_response(200)
        self.end_headers()
        for data in [*(json.dumps(chunk, ensure_ascii=False) for chunk in chunks), "[DONE]"]:
            self.wfile.write(f"data: {data}\n\n".encode("utf-8"))

    def send(self, status, value):
        raw = json.dumps(value, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def log_message(self, *args):
        pass


def fetch(base, path, body=None, kind="application/json"):
    """返回 (状态码, 响应头加正文的原文, 解析好的 JSON)，不因错误码抛异常。"""
    data = body if body is None or isinstance(body, bytes) else json.dumps(body).encode("utf-8")
    request = urllib.request.Request(base + path, data, {"Content-Type": kind})
    try:
        response = OPENER.open(request, timeout=10)
    except urllib.error.HTTPError as error:
        response = error
    with response:
        raw = response.read()
        return response.status, str(response.headers).encode("utf-8") + raw, json.loads(raw)


def upload(base, text=FAKE_TEXT):
    query = urllib.parse.urlencode({"name": "测试资料.txt", "pages": ""})
    return fetch(base, f"/api/import/read?{query}", text.encode("utf-8"), "application/octet-stream")


KEY_SHAPE = re.compile(r"sk-[A-Za-z0-9]{16,}")
SOURCES = {".py", ".js", ".html", ".css", ".json", ".md", ".txt"}


def scan_project():
    """项目文件里像密钥的字符串，和当前环境里的真密钥。只报文件名，不把找到的内容打印出来。"""
    real = llm.api_key().encode("utf-8")
    scanned = 0
    for path in sorted(ROOT.rglob("*")):
        if not path.is_file() or ".git" in path.relative_to(ROOT).parts:
            continue
        raw = path.read_bytes()
        # 太短的值（比如随手填的 test）到处都是，搜它没有意义
        if len(real) >= 16 and real in raw:
            raise RuntimeError(f"环境变量 DEEPSEEK_API_KEY 的值出现在 {path.relative_to(ROOT)} 里")
        if path.suffix.lower() in SOURCES:
            scanned += 1
            if KEY_SHAPE.search(raw.decode("utf-8", "replace")):
                raise RuntimeError(f"{path.relative_to(ROOT)} 里有像密钥的字符串")
    return scanned


def check_key_leak():
    """第 11 项。假密钥配上本机假接口，走完导入和学习，再制造一次 401，然后到处搜这个密钥。"""
    scanned = scan_project()
    key = "sk-" + secrets.token_hex(24)
    responses = []

    def visit(*args, wanted=200, send=fetch):
        status_code, raw, value = send(*args)
        responses.append(raw)
        expect(f"{args[1:2] or '上传'} 的状态码", status_code, wanted)
        return value

    def wait(base, ready):
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            state = visit(base, "/api/import")
            if ready(state):
                return state
            time.sleep(0.05)
        raise RuntimeError("导入 30 秒没有走完")

    with tempfile.TemporaryDirectory() as folder, FakeDeepSeek() as fake:
        env = {
            **child_env(),
            "DEEPSEEK_API_KEY": key,
            "DEEPSEEK_BASE_URL": f"http://127.0.0.1:{fake.server_port}",
            "NO_PROXY": "127.0.0.1",
            "no_proxy": "127.0.0.1",
        }
        with app_server(["--data", folder], env=env, show_output=False) as (base, _, log):
            visit(base, send=upload)
            wait(base, lambda state: state["draft"]["stage"] == "read")
            visit(base, "/api/import/outline", {})
            wait(base, lambda state: state["draft"]["stage"] == "outline")
            visit(base, "/api/import/start", {"chapters": [0]})
            wait(base, lambda state: not state["active"])
            following = visit(base, "/api/home")["next"]
            if not following:
                raise RuntimeError("假接口生成的内容没有出现在首页")
            section = visit(base, f"/api/section?family={following['family']}")
            question = next(card for card in section["cards"] if card["type"] == "check")
            visit(base, "/api/answer", {"card": question["id"], "picked": question["answer"]})
            for path in ("/api/outline", "/api/wrong"):
                visit(base, path)

            fake.fail_with = 401
            visit(base, send=upload)
            wait(base, lambda state: state["draft"]["stage"] == "read")
            visit(base, "/api/import/outline", {})
            draft = wait(base, lambda state: state["draft"]["stage"] == "read")["draft"]
            if "401" not in (draft["error"] or ""):
                raise RuntimeError("接口返回 401 后，页面没有写明原因")
            log.seek(0)
            output = log.read()

        if len(fake.seen) < 2 or any(got != key for _, got in fake.seen):
            raise RuntimeError("假接口没有收到这个密钥，搜不到它说明不了问题")
        files = {str(path.relative_to(folder)): path.read_bytes() for path in Path(folder).rglob("*") if path.is_file()}
        for name in ("study.db", "calls.jsonl", "questions.jsonl", "topic.json"):
            if not any(path.endswith(name) for path in files):
                raise RuntimeError(f"数据目录里没有 {name}，这次运行不完整")
        places = {**{f"数据文件 {name}": raw for name, raw in files.items()}, "程序输出": output}
        places |= {f"第 {number} 个接口响应": raw for number, raw in enumerate(responses, 1)}
        leaked = [place for place, raw in places.items() if key.encode("utf-8") in raw]
        if leaked:
            raise RuntimeError(f"密钥出现在 {len(leaked)} 处：{'；'.join(leaked[:3])}")
    return (
        f"扫描 {scanned} 个源文件，写死的密钥 0 处；假接口收到假密钥 {len(fake.seen)} 次（含 1 次 401），"
        f"在 {len(files)} 个数据文件、程序输出和 {len(responses)} 个接口响应里搜到 0 次"
    )


def check_no_key():
    """第 12 项。日常模式和演示模式各走一遍。"""
    env = {name: value for name, value in child_env().items() if not name.upper().endswith("_API_KEY")}

    def refused(base, reason):
        attempts = [upload(base)]
        for path, body in (("outline", {}), ("start", {"chapters": [0]}), ("resume", {"topic": 1})):
            attempts.append(fetch(base, f"/api/import/{path}", body))
        for code, _, value in attempts:
            expect("提交导入的状态码", code, 409)
            if reason not in value.get("notice", ""):
                raise RuntimeError(f"提交导入的说明里没有写明“{reason}”：{value}")
        if reason not in call(base, "/api/import")["message"]:
            raise RuntimeError(f"导入页没有写明“{reason}”")

    def study(base):
        section = call(base, f"/api/section?family={call(base, '/api/home')['next']['family']}")
        number, card = next((n, c) for n, c in enumerate(section["cards"]) if c["type"] == "check")
        call(base, "/api/progress", {"family": section["family"], "card": number})
        call(base, "/api/answer", {"card": card["id"], "picked": card["answer"]})
        again = call(base, f"/api/section?family={section['family']}")
        expect("重新打开后的位置和作答", (again["card"], again["cards"][number]["picked"]), (number, card["answer"]))

    with tempfile.TemporaryDirectory() as folder:
        topic = Topic.create(Path(folder, "topics", "1"), material.read("测试资料.txt", FAKE_TEXT.encode("utf-8")))
        topic.draw_outline(lambda purpose, section, system, user, *_: fake_reply(purpose, user))
        topic.confirm([0])
        topic.build("0-0", lambda purpose, section, system, user, *_: fake_reply(purpose, user))
        with app_server(["--data", folder], env=env) as (base, *_):
            refused(base, "DEEPSEEK_API_KEY")
            study(base)
    with app_server(["--demo"], env=env) as (base, *_):
        refused(base, "演示模式")
        study(base)
    return "日常模式和演示模式各提交 4 种导入请求，都返回 409 并写明原因；程序没有退出，之后能打开卡片并保存作答"


def check_review():
    """第 10 项。先用模拟模型送 4 道题，其中 1 道的标注始终是错的；再核对演示数据里的记录。"""
    sent = []

    def ask(purpose, section, system, user, *_):
        if purpose == "verify":
            sent.append((system, user))
            return fake_reply(purpose, user)
        expect("重做不一致之后的调用", purpose, "repair")
        return bad

    def item(number, question):
        explain = {"title": "什么是队列", "body": "队列的定义。"}
        return {"id": str(number), "concept": "队列", "explain": explain, "question": question, "room": 300, "pages": [1]}

    bad = {**fake_question("队列", 4), "answer": 1}
    questions = [*(fake_question("队列", number) for number in (1, 2, 3)), bad]
    versions = []
    results = [generate.review(ask, versions.append, "0-0", item(n, q)) for n, q in enumerate(questions, 1)]
    expect("4 道题是否入库", [result is not None for result in results], [True, True, True, False])
    for result in results[:3]:
        expect("入库的题标注的答案", result["options"][result["answer"]][:2], "正确")
        expect("入库的题重做得到的答案", result["review"]["answer"], result["answer"])
        expect("入库的题记下的指纹", result["review"]["of"], generate.fingerprint(result))
    expect("标注错的题各版本的结果", [v["outcome"] for v in versions if v["id"] == "4"], ["rewrite", "rewrite", "drop"])
    expect("发给校验的次数", len(sent), 6)
    # 除了题干和选项以外，每次发的内容必须一模一样，才不会夹带答案
    for system, user in sent:
        expect("校验用的系统提示词", system, generate.VERIFY_SYSTEM)
        heading, content = user.split("\n", 1)
        expect("校验内容的开头", heading, "# 题目")
        content = json.loads(content)
        expect("发给校验的字段", sorted(content), ["options", "question"])
        if re.search("解析|解题过程", user):
            raise RuntimeError("发给校验的内容里有解析或解题过程")

    questions = [(key, q) for key, family in demo_families(demo_data()) for q in questions_in(family)]
    problems = []
    for key, question in questions:
        review = question.get("review")
        if not review:
            problem = "没有独立重做的记录"
        elif review.get("answer") != question["answer"]:
            problem = "重做的答案与标注不一致"
        elif review.get("of") != generate.fingerprint(question):
            problem = "指纹对不上，题干或选项和重做时不一样"
        else:
            continue
        problems.append(f"{key}“{question['question'][:20]}”{problem}")
    if problems:
        raise RuntimeError(f"演示数据 {len(questions)} 道题里 {len(problems)} 道没通过：{'；'.join(problems[:3])}")
    return (
        "模拟模型的 4 道题入库 3 道、丢弃 1 道，发给校验的内容里只有题干和选项；"
        f"演示数据核对了 {len(questions)} 道题，都有独立重做的记录，重做答案与标注一致，指纹与当前题干和选项相符"
    )


def seconds_for(request):
    start = time.perf_counter()
    with OPENER.open(request, timeout=5) as response:
        response.read()
    return time.perf_counter() - start


def check_speed():
    with demo_server() as (base, _):
        opening = max(seconds_for(base + "/") + seconds_for(base + "/api/home") for _ in range(20))
        with OPENER.open(base + "/api/home", timeout=5) as response:
            section = json.load(response)["next"]
        turning = 0
        for i in range(20):
            body = json.dumps({"family": section["family"], "card": i % section["total"]}).encode("utf-8")
            request = urllib.request.Request(base + "/api/progress", body, {"Content-Type": "application/json"})
            turning = max(turning, seconds_for(request))
    detail = f"打开首页最慢 {opening * 1000:.1f} 毫秒，翻到下一张最慢 {turning * 1000:.1f} 毫秒（只计服务端响应，不含浏览器绘制）"
    if max(opening, turning) > 0.5:
        raise RuntimeError(f"超过 500 毫秒：{detail}")
    return f"各测 20 次，{detail}"


# (编号, 名称, 检查函数)
CHECKS = [
    (1, "只靠 Python 就能跑", check_python_only),
    (2, "不配密钥、不联网", check_offline),
    (3, "演示数据够用", check_demo_data),
    (4, "一节的大小", check_section_size),
    (5, "随时可断", check_interruption),
    (6, "小练习", check_practice),
    (7, "错题本", check_wrong_book),
    (8, "不制造压力", check_no_pressure),
    (9, "掌握度规则", check_mastery),
    (10, "选择题校验", check_review),
    (11, "密钥不外泄", check_key_leak),
    (12, "没有密钥时", check_no_key),
    (13, "响应时间", check_speed),
]


# ---- 真实导入：python check.py --llm 课件.pdf ----

PURPOSE_NAMES = {"outline": "出大纲", "write": "写卡片", "rewrite": "重写整节", "verify": "独立重做", "repair": "重写题目"}


def size_problems(family):
    """第 4 项的要求：一节 3–5 张，单张正文不超过 300 字，整节不超过 1200 字。按显示出来的字算。"""
    cards = family.get("cards", [])
    texts = [[card["question"], *card["options"]] if card["type"] == "check" else [card["body"]] for card in cards]
    chars = [sum(map(visible_length, parts)) for parts in texts]
    problems = [] if 3 <= len(chars) <= 5 else [f"有 {len(chars)} 张卡"]
    problems += [f"有一张 {count} 字" for count in chars if count > 300]
    return problems + ([f"整节 {sum(chars)} 字"] if sum(chars) > 1200 else [])


def show_balance(when):
    try:
        print(f"{when}的余额：{llm.balance()} 元")
    except llm.Stop as stop:
        print(f"{when}的余额查不到：{stop}")


def open_run(args):
    """新建或接着用一个 runs/ 目录，返回里面的主题。"""
    if args.resume:
        folder = Path(args.resume)
        if not (folder / "material.json").exists():
            raise material.Unreadable(f"{folder} 不是一次真实导入的结果目录。")
        return Topic(folder)
    path = Path(args.llm)
    if not path.is_file():
        raise material.Unreadable(f"找不到文件 {path}。")
    source = material.read(path.name, path.read_bytes(), args.pages)
    model = re.sub(r"[^\w.-]", "-", llm.model_name())
    return Topic.create(ROOT / "runs" / f"{datetime.now():%Y%m%d-%H%M%S}-{model}", source)


def run_llm(args):
    if not llm.api_key():
        print("没有检测到环境变量 DEEPSEEK_API_KEY，不能真实导入。设置好密钥后再运行。")
        return 2
    try:
        topic = open_run(args)
    except material.Unreadable as error:
        print(error)
        return 2
    source = topic.material
    print(f"资料：{source['name']}，共 {source['total']} 页，选中 {len(source['selected'])} 页，{source['chars']} 字")
    print(f"没有文字的页：{material.format_pages(source['empty']) or '无'}")
    print(f"结果目录：{topic.folder}")
    print(f"模型：{llm.model_name()}")
    show_balance("运行前")

    def log(entry):
        topic.log_call(entry)
        tokens = entry["tokens"]
        parts = [
            f"第 {len(topic.calls)} 次调用",
            f"{PURPOSE_NAMES[entry['purpose']]} {entry['section'] or ''}".strip(),
            f"{entry['seconds']} 秒",
            f"输入 {tokens['hit'] + tokens['miss']}，输出 {tokens['output']}（思考 {tokens['reasoning']}）",
            *([f"第 {entry['retry']} 次重试"] if entry["retry"] else []),
            *([entry["error"].rstrip("。")] if entry["error"] else []),
            *(["用量未知"] if entry["usage_unknown"] else []),
            *([f"上一稿的问题：{' '.join(entry['problems'])}"] if entry.get("problems") else []),
        ]
        print("  " + "，".join(parts), flush=True)

    ask = llm.Client(log).ask
    try:
        if topic.outline is None:
            topic.draw_outline(ask)
        if topic.data is None:
            topic.confirm(range(len(topic.outline["chapters"])))
        print(f"大纲：{topic.data['topic']}")
        for key, family in topic.sections():
            print(f"  {key} {family['title']}：{'、'.join(family['concepts'])}（第 {material.format_pages(family['pages'])} 页）")
        print(f"大纲没有用到的页：{material.format_pages(topic.outline['unused']) or '无'}")
        waiting = [(key, family) for key, family in topic.sections() if "cards" not in family]
        for key, family in waiting[: args.sections]:
            print(f"开始生成 {key} {family['title']}", flush=True)
            topic.build(key, ask)
            made = dict(topic.sections())[key]
            print(f"{key} 生成失败：{made['error']}" if "error" in made else f"{key} 生成好了", flush=True)
    except (generate.Failed, llm.Stop) as error:
        print(f"中途停下：{error}")
    except KeyboardInterrupt:
        print("已手动停下。正在进行的调用（最多 4 次）来不及记进来，但可能已经计费。")
    return report_run(topic, only_outline=args.sections == 0)


def report_run(topic, only_outline):
    record = topic.record()
    calls, tokens, questions = record["calls"], record["tokens"], record["questions"]
    print("\n生成记录（完整内容在 record.json）")
    print(f"调用 {sum(calls.values())} 次：" + "，".join(f"{name} {calls[key]}" for key, name in PURPOSE_NAMES.items()))
    print(f"其中重试 {record['retried']} 次")
    print(f"token：输入命中 {tokens['hit']}，输入未命中 {tokens['miss']}，输出 {tokens['output']}，其中思考 {tokens['reasoning']}")
    if record["usage_unknown"]:
        print(f"另有 {record['usage_unknown']} 次调用中途断开，用量未知，没有算进 token")
    print(
        f"题目：出了 {questions['written']} 道，重写过 {questions['rewritten']} 道（共 {questions['rewrites']} 次），"
        f"丢弃 {questions['dropped']} 道，入库 {questions['stored']} 道，因整节没做成或中途停下没入库 {questions['unused']} 道"
    )
    show_balance("运行后")
    more = f'接着生成没做好的节：python check.py --llm --resume "{topic.folder}"'
    if only_outline:
        print(more)
        return 0 if topic.data else 1

    ready = [(key, family) for key, family in (topic.sections() if topic.data else []) if "cards" in family]
    size = [f"{key} {problem}" for key, family in ready for problem in size_problems(family)]
    stored = [q for _, family in ready for q in [*family["cards"], *family["practice"]] if "options" in q]
    disagree = [q["question"] for q in stored if q.get("review", {}).get("answer") != q["answer"]]
    print("\n第 17 项 真实导入")
    results = [
        (len(ready) >= 3, f"至少生成 3 节：生成了 {len(ready)} 节，大纲共 {record['sections']['total']} 节"),
        (bool(ready) and not size, f"每节 3–5 张、单张不超过 300 字、整节不超过 1200 字：{'；'.join(size) or f'核对了 {len(ready)} 节'}"),
        (bool(stored) and not disagree, f"入库的题全部通过独立重做：{len(stored)} 道里不一致 {len(disagree)} 道"),
    ]
    for passed, line in results:
        print(f"[{'PASS' if passed else 'FAIL'}] {line}")
    if len(ready) < record["sections"]["total"] or topic.data is None:
        print(more)
    return 0 if all(passed for passed, _ in results) else 1


def main():
    # 输出被重定向时，Windows 会用本地编码，打不出来的字符换成问号，不要因此中断
    sys.stdout.reconfigure(errors="replace")
    parser = argparse.ArgumentParser(description="验收脚本。不带参数时逐项检查，不联网、不花钱。")
    parser.add_argument("--llm", nargs="?", const="", metavar="资料", help="真实导入一份资料，会调用 DeepSeek 并产生费用")
    parser.add_argument("--pages", default="", metavar="页码", help="只用这些页，如 2-15,49-57；省略就是全部")
    parser.add_argument("--sections", type=int, metavar="N", help="这次最多生成 N 节；0 表示只出大纲；省略就是全部")
    parser.add_argument("--resume", metavar="目录", help="接着生成 runs/ 下某次没做完的节")
    args = parser.parse_args()
    if args.llm is None:
        if args.resume or args.pages or args.sections is not None:
            parser.error("--pages、--sections、--resume 要和 --llm 一起用")
        return check_all()
    if bool(args.llm) == bool(args.resume):
        parser.error("--llm 后面写资料的路径；或者写 --llm --resume 目录")
    if args.sections is not None and args.sections < 0:
        parser.error("--sections 不能是负数")
    return run_llm(args)


def check_all():
    passed = 0
    for number, name, check in CHECKS:
        try:
            result, detail = "PASS", check()
        except Exception as error:
            result, detail = "FAIL", str(error) or type(error).__name__
        passed += result == "PASS"
        print(f"[{result}] {number} {name}：" + " | ".join(detail.splitlines()), flush=True)
    if passed == len(CHECKS):
        print("ACCEPTED")
        return 0
    print(f"未完成：通过 {passed} 项，失败 {len(CHECKS) - passed} 项")
    return 1


if __name__ == "__main__":
    sys.exit(main())
