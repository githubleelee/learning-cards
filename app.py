import argparse
import contextlib
import ipaddress
import json
import os
import random
import socket
import socketserver
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

from mastery import family_state, pick_questions
from store import Store
from topics import Importer, Notice, Refused

ROOT = Path(__file__).resolve().parent
DATA = ROOT / "demo" / "transformer.json"
IMAGES = ROOT / "demo" / "images"
IMAGE_URL = "/demo-images/"
TYPES = {
    ".html": "text/html; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".woff2": "font/woff2",
    ".png": "image/png",
    ".svg": "image/svg+xml",
}
STATIC = {"/": "index.html", "/app.js": "app.js", "/style.css": "style.css"}
# 地址里带版本号，换版本以后浏览器不会用到旧缓存。index.html 里的地址要跟着改
KATEX = "/katex-0.19.4/"
MAX_BODY = 10 * 1024
MAX_UPLOAD = 30 * 1024 * 1024
REMOTE = "导入资料会花钱，只能在运行程序的那台电脑上操作。"
# 打印网址时去掉的地址（回环、没分到地址的网卡、代理软件的虚拟地址）和家里、学校常用的内网地址
UNREACHABLE = [ipaddress.ip_network(n) for n in ("127.0.0.0/8", "169.254.0.0/16", "198.18.0.0/15")]
PRIVATE = [ipaddress.ip_network(n) for n in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")]


def concept_key(question):
    """作答记录和掌握度用的概念名，前面带主题编号，不同主题里的同名概念才不会混。"""
    return f"{question['id'].split('-')[0]}:{question['concept']}"


class Course:
    """全部主题。编号的写法是 主题-章-族-卡，演示数据的主题编号是 0。"""

    def __init__(self, store):
        self.store = store
        self.topics = {}  # {主题编号: 主题}，按编号从小到大
        self.making = None  # 正在生成的那一节
        self.random = random.Random()
        self.rebuild()

    def add_topic(self, number, data):
        self.topics = {**self.topics, number: data}
        self.rebuild()

    def rebuild(self):
        """重建索引，只收已经生成好的节。"""
        families = {}  # 按大纲顺序
        cards = {}
        questions = {}  # 节内检验卡和练习专用题
        for number, data in self.topics.items():
            for i, chapter in enumerate(data["chapters"]):
                for j, family in enumerate(chapter["families"]):
                    if "cards" not in family:
                        continue
                    key = f"{number}-{i}-{j}"
                    family = {
                        **family,
                        "id": key,
                        "topic": number,
                        "chapter": chapter["title"],
                        "cards": [{**card, "id": f"{key}-{k}"} for k, card in enumerate(family["cards"])],
                        "practice": [{**q, "id": f"{key}-p{k}"} for k, q in enumerate(family["practice"])],
                    }
                    families[key] = family
                    cards.update({card["id"]: card for card in family["cards"]})
                    questions.update({card["id"]: card for card in family["cards"] if card["type"] == "check"})
                    questions.update({question["id"]: question for question in family["practice"]})
        # 后台线程生成好一节就来重建，所以换成新的字典，不改别的请求正在遍历的旧字典
        self.cards, self.questions, self.families = cards, questions, families

    def family(self, key):
        if not isinstance(key, str):
            raise Refused(400, "family 要是字符串")
        if key not in self.families:
            raise Refused(404, "没有这一节")
        return self.families[key]

    def wrong_book(self):
        wrong = self.store.wrong()
        chapters = []
        for number, data in self.topics.items():
            for i, chapter in enumerate(data["chapters"]):
                questions = [self.wrong_view(key, *wrong[key]) for key in wrong if key.startswith(f"{number}-{i}-")]
                if questions:
                    title = f"{data['topic']} / {chapter['title']}" if len(self.topics) > 1 else chapter["title"]
                    chapters.append({"title": title, "questions": questions})
        return {"chapters": chapters}

    def wrong_view(self, key, picked, corrected):
        question = self.questions[key]
        family = self.families[key.rsplit("-", 1)[0]]
        explain = next(c for c in family["cards"] if c["type"] == "explain" and c["concept"] == question["concept"])
        return {
            **{f: question[f] for f in ("id", "concept", "question", "options", "answer", "explanation")},
            "picked": picked,
            "corrected": corrected,
            "explain": {f: explain[f] for f in ("type", "concept", "title", "body", "image") if f in explain},
        }

    def next_section(self):
        progress = self.store.progress()
        unfinished = [key for key in self.families if key not in progress or not progress[key][1]]
        if not unfinished:
            return None
        started = [key for key in unfinished if key in progress]
        if started:
            key = max(started, key=lambda k: progress[k][2])
        else:
            # 刚学完一节时，优先接着同一个主题往下学
            recent = self.recent_topic(progress)
            key = next((k for k in unfinished if self.families[k]["topic"] == recent), unfinished[0])
        family = self.families[key]
        return {
            "family": key,
            "chapter": family["chapter"],
            "title": family["title"],
            "card": progress[key][0] if key in progress else 0,
            "total": len(family["cards"]),
            "started": key in progress,
        }

    def recent_topic(self, progress):
        """最近学过的主题编号，没学过时是第一个主题。"""
        touched = [key for key in self.families if key in progress]
        if touched:
            return self.families[max(touched, key=lambda k: progress[k][2])]["topic"]
        return next(iter(self.topics), None)

    def home(self):
        practice = None
        if self.store.mastery():
            group = self.pending()
            practice = {"at": group["at"] if group else None, "total": len(group["questions"]) if group else None}
        following = self.next_section()
        if following:
            state, topic = "learning", self.families[following["family"]]["topic"]
        else:
            state = "finished" if self.families else "making" if self.topics else "empty"
            topic = self.recent_topic(self.store.progress())
        return {
            "placeholder": any(data["placeholder"] for data in self.topics.values()),
            "state": state,
            "topic": self.topics[topic]["topic"] if self.topics else None,
            "next": following,
            "practice": practice,
        }

    def outline(self):
        return {"topics": [self.outline_topic(number) for number in self.topics]}

    def outline_topic(self, number):
        families = self.families
        mastery = self.store.mastery()
        progress = self.store.progress()
        current = (self.next_section() or {}).get("family")
        data = self.topics[number]

        def row(key, source):
            states = ["untouched"]
            if key in families:
                status = "ready"
                states = [mastery.get(concept_key(card), ("untouched", None))[0] for card in families[key]["cards"]]
            else:
                status = "running" if key == self.making else "failed" if "error" in source else "waiting"
            return {
                "family": key,
                "title": source["title"],
                "status": status,
                "error": source.get("error"),
                "state": family_state(states),
                "done": key in progress and progress[key][1],
                "current": key == current,
            }

        chapters = [
            {
                "title": chapter["title"],
                "families": [row(f"{number}-{i}-{j}", family) for j, family in enumerate(chapter["families"])],
            }
            for i, chapter in enumerate(data["chapters"])
        ]
        return {"topic": data["topic"], "chapters": chapters}

    def section(self, key):
        family = self.family(key)
        card, done, _ = self.store.progress().get(key, (0, False, 0))
        answered = self.store.answered("section")
        cards = [
            {**c, "picked": answered.get(c["id"], (None,))[0]} if c["type"] == "check" else c for c in family["cards"]
        ]
        return {
            "family": key,
            "chapter": family["chapter"],
            "title": family["title"],
            "summary": family["summary"],
            "cards": cards,
            "card": card,
            "done": done,
        }

    def pending(self):
        """没做完的那一组：只认最新的一组。"""
        group = self.store.practice()
        return group if group and not group["done"] else None

    def group(self, number):
        if type(number) is not int:
            raise Refused(400, "practice 要是整数")
        # 超出 SQLite 整数范围的组号会让查询抛异常
        group = self.store.practice(number) if 0 < number < 2**63 else None
        if group is None:
            raise Refused(404, "没有这一组练习")
        return group

    def practice_view(self, group):
        answered = self.store.answered(f"practice:{group['id']}")
        fields = ("id", "concept", "question", "options", "answer", "explanation")
        questions = [
            {**{f: self.questions[key][f] for f in fields}, "picked": answered.get(key, (None,))[0]}
            for key in group["questions"]
        ]
        return {"practice": group["id"], "questions": questions, "at": group["at"]}

    def current_practice(self):
        group = self.pending()
        if group is None:
            raise Refused(404, "没有没做完的练习")
        return self.practice_view(group)

    def new_practice(self, body):
        if body:
            raise Refused(400, "请求体要是 {}")
        mastery = self.store.mastery()
        if not mastery:
            raise Refused(400, "还没有学过的概念")
        concepts = {}
        for key, question in self.questions.items():
            name = concept_key(question)
            if name in mastery:
                concepts.setdefault(name, (mastery[name][1], []))[1].append(key)
        abandoned = self.pending()
        avoid = set(abandoned["questions"]) if abandoned else set()
        picked = pick_questions(concepts, self.store.counts(), avoid, self.random)
        return self.practice_view(self.store.practice(self.store.add_practice(picked)))

    def save_practice_progress(self, body):
        if set(body) == {"practice", "done"} and body["done"] is True:
            return self.finish_practice(self.group(body["practice"]))
        if set(body) != {"practice", "card"}:
            raise Refused(400, "要 practice 加 card，或 practice 加 done: true")
        group = self.group(body["practice"])
        if type(body["card"]) is not int or not 0 <= body["card"] < len(group["questions"]):
            raise Refused(400, "card 超出范围")
        self.store.save_practice_position(group["id"], body["card"])
        return {}

    def finish_practice(self, group):
        answered = self.store.answered(f"practice:{group['id']}")
        if any(key not in answered for key in group["questions"]):
            raise Refused(400, "还有题没答")
        self.store.finish_practice(group["id"])
        mastery = self.store.mastery()
        concepts = {concept_key(self.questions[key]): self.questions[key]["concept"] for key in group["questions"]}
        names = list(concepts.values())

        def label(key):
            # 两个主题里的同名概念一起出现时，写明是哪个主题的
            name = concepts[key]
            return name if names.count(name) == 1 else f"{name}（{self.topics[int(key.split(':')[0])]['topic']}）"

        return {
            "correct": sum(answered[key][1] for key in group["questions"]),
            "total": len(group["questions"]),
            "concepts": [{"name": label(key), "state": mastery[key][0]} for key in concepts],
        }

    def save_progress(self, body):
        if "practice" in body:
            return self.save_practice_progress(body)
        if set(body) == {"family", "done"} and body["done"] is True:
            self.family(body["family"])
            self.store.finish(body["family"])
            return {"next": self.next_section()}
        if set(body) != {"family", "card"}:
            raise Refused(400, "要 family 加 card，或 family 加 done: true")
        family = self.family(body["family"])
        # bool 是 int 的子类，要挡掉
        if type(body["card"]) is not int or not 0 <= body["card"] < len(family["cards"]):
            raise Refused(400, "card 超出范围")
        self.store.save_position(body["family"], body["card"])
        return {}

    def save_answer(self, body):
        if set(body) - {"practice", "redo"} != {"card", "picked"} or not isinstance(body["card"], str):
            raise Refused(400, "要 card 和 picked，练习里再加 practice，重练里再加 redo")
        if "practice" in body and "redo" in body:
            raise Refused(400, "practice 和 redo 不能同时出现")
        key = body["card"]
        if "redo" in body:
            if not isinstance(body["redo"], str) or not 1 <= len(body["redo"]) <= 64:
                raise Refused(400, "redo 要是 1 到 64 个字符的字符串")
            if key not in self.store.wrong():
                raise Refused(400, "这道题不在错题本里")
            origin = f"redo:{body['redo']}"
        elif "practice" in body:
            group = self.group(body["practice"])
            if key not in group["questions"]:
                raise Refused(400, "这道题不在这一组里")
            origin = f"practice:{group['id']}"
        else:
            if key not in self.cards and key not in self.questions:
                raise Refused(404, "没有这张卡")
            if key not in self.cards or key not in self.questions:
                raise Refused(400, "只接受节内检验卡")
            origin = "section"
        question = self.questions[key]
        picked = body["picked"]
        if type(picked) is not int or not 0 <= picked < len(question["options"]):
            raise Refused(400, "picked 超出范围")
        picked, correct = self.store.answer(key, concept_key(question), picked, picked == question["answer"], origin)
        return {"picked": picked, "correct": correct}


def load_pages():
    """{地址: (类型, 内容, 缓存方式)}。只有这里列出的地址能访问，请求的路径不会拿去拼文件路径。"""
    web = ROOT / "web"
    pages = {path: (web / name, "no-store") for path, name in STATIC.items()}
    for file in (web / "katex").rglob("*"):
        if file.suffix in TYPES:
            pages[KATEX + file.relative_to(web / "katex").as_posix()] = (file, "max-age=86400")
    return {path: (TYPES[file.suffix], file.read_bytes(), cache) for path, (file, cache) in pages.items()}


def load_images():
    """演示数据的图片，{地址: (类型, 内容, 缓存方式)}。目录不存在时一张也没有。"""
    return {
        IMAGE_URL + file.name: (TYPES[file.suffix], file.read_bytes(), "no-store")
        for file in IMAGES.glob("*")
        if file.suffix in (".png", ".svg")
    }


def missing_images(topic, images):
    """卡片引用了、但没有读到的图片名。"""
    families = [family for chapter in topic["chapters"] for family in chapter["families"]]
    names = {card["image"]["file"] for family in families for card in family.get("cards", []) if "image" in card}
    return sorted(name for name in names if IMAGE_URL + name not in images)


def lan_addresses():
    """手机可能访问得到的本机 IPv4 地址，最像的排在前面。"""
    found = []
    # 两种来源各有漏掉的时候，合起来用。哪一步出错都不能影响启动
    with contextlib.suppress(Exception):
        found += [item[4][0] for item in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET)]
    with contextlib.suppress(Exception), socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
        # UDP 的 connect 只选出口网卡，不发任何包
        probe.connect(("192.0.2.1", 9))
        found.append(probe.getsockname()[0])

    addresses = [ipaddress.ip_address(text) for text in dict.fromkeys(found)]
    usable = [a for a in addresses if not any(a in network for network in UNREACHABLE)]
    # .1 结尾的多半是虚拟网卡或代理，放后面；电脑开热点时手机要用的正是它，所以不去掉
    usable.sort(key=lambda a: (not any(a in network for network in PRIVATE), str(a).endswith(".1")))
    return [str(a) for a in usable]


class Server(ThreadingHTTPServer):
    # Windows 上 SO_REUSEADDR 会让两个程序同时占住同一个端口
    allow_reuse_address = os.name != "nt"
    # 默认队列只有 5，几个请求同时到时会有连接被重置
    request_queue_size = 64

    def __init__(self, address, course, importer, images):
        super().__init__(address, Handler)
        self.course = course
        self.importer = importer
        # 网页启动时读进内存：运行中的程序只发自己那一版，不会出现旧程序配新网页
        self.pages = {**load_pages(), **images}

    def server_bind(self):
        # Windows 上 127.0.0.1 和 0.0.0.0 的同一个端口默认能被两个程序分别占住，电脑和手机会看到不同的数据
        if os.name == "nt":
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        # 跳过 HTTPServer 的同名方法：它会反查主机名，绑 0.0.0.0 时在 Windows 上要等十几秒，而查到的名字用不到
        socketserver.TCPServer.server_bind(self)


class Handler(BaseHTTPRequestHandler):
    # 请求体没发够时不让线程一直挂着
    timeout = 10

    def do_GET(self):
        # 中文文件名在请求里是转义过的。解开以后仍然只在清单里查
        page = self.server.pages.get(unquote(self.path))
        if page:
            self.reply(200, *page)
        else:
            self.respond(self.get_api)

    def do_POST(self):
        self.respond(self.post_api)

    def respond(self, handle):
        try:
            status, result = 200, handle()
        except Refused as refused:
            status, message = refused.args
            result = {"notice" if isinstance(refused, Notice) else "error": message}
        body = json.dumps(result, ensure_ascii=False).encode("utf-8")
        self.reply(status, "application/json; charset=utf-8", body, "no-store")

    def get_api(self):
        url = urlsplit(self.path)
        course = self.server.course
        if url.path == "/api/home":
            return course.home()
        if url.path == "/api/outline":
            return course.outline()
        if url.path == "/api/section":
            return course.section(parse_qs(url.query).get("family", [None])[0])
        if url.path == "/api/practice":
            return course.current_practice()
        if url.path == "/api/wrong":
            return course.wrong_book()
        if url.path == "/api/import":
            importer = self.server.importer
            # 演示模式的导入页只有生成记录，别的设备也能看
            if importer.folder is not None and not self.local():
                return {"mode": "remote", "message": REMOTE}
            return importer.state()
        raise Refused(404, "没有这个页面")

    def post_api(self):
        url = urlsplit(self.path)
        if url.path.startswith("/api/import") and not self.local():
            self.discard(self.body_length())
            raise Notice(403, REMOTE)
        if url.path == "/api/import/read":
            raw = self.read_upload()
            query = parse_qs(url.query)
            return self.server.importer.read(query.get("name", [""])[0], query.get("pages", [""])[0], raw)
        body = self.read_json()
        if self.path == "/api/progress":
            return self.server.course.save_progress(body)
        if self.path == "/api/answer":
            return self.server.course.save_answer(body)
        if self.path == "/api/practice":
            return self.server.course.new_practice(body)
        if self.path == "/api/import/outline":
            return self.server.importer.draw_outline()
        if self.path == "/api/import/start":
            return self.server.importer.confirm(body)
        if self.path == "/api/import/resume":
            return self.server.importer.resume(body)
        raise Refused(404, "没有这个接口")

    def local(self):
        """请求是不是来自运行程序的这台电脑。只看连接两端的地址，请求头是对方可以随便写的。"""
        source = self.client_address[0]
        # 同一台电脑用自己的局域网地址访问时，来源地址就是连接的本机地址
        return ipaddress.ip_address(source).is_loopback or source == self.connection.getsockname()[0]

    def discard(self, length):
        """读掉请求体，不留在内存里。不读完就回话，连接会被重置，对方收不到状态码和说明。"""
        while length > 0 and (chunk := self.rfile.read(min(length, 1 << 20))):
            length -= len(chunk)

    def body_length(self):
        try:
            length = int(self.headers["Content-Length"])
        except (TypeError, ValueError):
            length = -1
        if length < 0:
            raise Refused(400, "缺少正确的 Content-Length")
        return length

    def read_upload(self):
        length = self.body_length()
        too_big = length > MAX_UPLOAD
        if too_big:
            self.discard(length)
        raw = b"" if too_big else self.rfile.read(length)
        # 这个类型同样是别的网站的页面没法跨域提交的
        if self.headers.get_content_type() != "application/octet-stream":
            raise Refused(415, "Content-Type 要是 application/octet-stream")
        self.server.importer.require()
        if too_big:
            raise Notice(413, "文件超过了 30 MB，请拆小一点再导入。")
        if not raw:
            raise Notice(400, "这个文件是空的。")
        return raw

    def read_json(self):
        length = self.body_length()
        # 先把请求体读掉再拒绝，否则连接被重置，对方收不到状态码
        raw = self.rfile.read(min(length, 1 << 20))
        # 只收 JSON，别的网站的页面就没法跨域提交
        if self.headers.get_content_type() != "application/json":
            raise Refused(415, "Content-Type 要是 application/json")
        if length > MAX_BODY:
            raise Refused(413, "请求体太大")
        try:
            body = json.loads(raw)
        except (ValueError, RecursionError):
            raise Refused(400, "不是合法的 JSON") from None
        if not isinstance(body, dict):
            raise Refused(400, "要一个 JSON 对象")
        return body

    def reply(self, status, kind, body, cache):
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", cache)
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


def main():
    parser = argparse.ArgumentParser(description="碎片学习卡：在浏览器里用零碎时间学知识卡片。", add_help=False)
    options = parser.add_argument_group("参数")
    options.add_argument("-h", "--help", action="help", help="显示这段说明后退出")
    options.add_argument("--demo", action="store_true", help="演示模式：用自带的数据，不需要密钥和网络")
    options.add_argument("--data", type=Path, default=ROOT / "data", metavar="目录", help="学习记录和主题存在哪里，默认是程序目录下的 data")
    options.add_argument("--port", type=int, default=8000, metavar="端口", help="监听的端口，默认 8000")
    options.add_argument("--lan", action="store_true", help="允许同一个 Wi-Fi 下的手机访问（没有密码），启动时打印手机要打开的网址")
    args = parser.parse_args()

    images = {}
    if args.demo:
        topic = json.loads(DATA.read_text(encoding="utf-8"))
        images = load_images()
        if missing := missing_images(topic, images):
            print(f"演示数据引用的图片找不到：{'、'.join(missing)}。图片要放在 {IMAGES} 里，后缀是 .png 或 .svg。")
            return 1
        course = Course(Store(":memory:"))
        course.add_topic(0, topic)
        folder = None
        placeholder = course.topics[0]["placeholder"]
        started = "演示模式已启动" + ("（目前是占位内容，不是正式演示数据）" if placeholder else "")
    else:
        args.data.mkdir(parents=True, exist_ok=True)
        course = Course(Store(args.data / "study.db"))
        folder = args.data / "topics"
        started = f"已启动，学习记录保存在 {args.data}"
    importer = Importer(folder, course)
    try:
        server = Server(("0.0.0.0" if args.lan else "127.0.0.1", args.port), course, importer, images)
    except OSError:
        flags = "".join(f"{name} " for name, used in (("--demo", args.demo), ("--lan", args.lan)) if used)
        print(f"端口 {args.port} 已被占用，可以换一个：python app.py {flags}--port 8001")
        return 1

    print(started)
    print(f"用浏览器打开 http://127.0.0.1:{args.port}/ ，按 Ctrl+C 停止")
    if args.lan:
        if addresses := lan_addresses():
            print("手机连同一个 Wi-Fi，打开下面的网址（有几个就逐个试）：")
            for address in addresses:
                print(f"  http://{address}:{args.port}/")
            print("同一个 Wi-Fi 下的人都能打开，没有密码。")
        else:
            print("没有找到局域网地址，请确认电脑已经连上 Wi-Fi。")
    sys.stdout.flush()
    with server:
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
