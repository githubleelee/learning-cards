"""主题的存盘，以及网页上的导入任务。"""
import json
import os
import re
import threading
import time
import traceback
from pathlib import Path

import generate
import llm
import material

NO_KEY = (
    "没有检测到环境变量 DEEPSEEK_API_KEY，所以不能导入资料。设置好密钥并重新启动程序后就可以用。"
    "已有的卡片、小练习和错题本不受影响。"
)
DEMO = "演示模式不调用大模型，不能导入资料。"
BUSY = "上一份资料还在处理，等它做完再试。"


class Refused(Exception):
    """请求不合要求，参数是 (状态码, 说明)。"""


class Notice(Refused):
    """同样是拒绝，但说明是写给用户看的，网页会原样显示。"""


def write_json(path, value):
    """先写临时文件再替换，中途断电或被杀掉也不会留下半个文件。"""
    draft = path.with_name(path.name + ".tmp")
    with open(draft, "w", encoding="utf-8") as out:
        json.dump(value, out, ensure_ascii=False, indent=1)
        out.flush()
        os.fsync(out.fileno())
    for _ in range(20):
        try:
            os.replace(draft, path)
            return
        except PermissionError:
            # Windows 上杀毒软件或索引服务会短暂占住文件
            time.sleep(0.1)
    os.replace(draft, path)


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None


def read_lines(path):
    """读 jsonl。程序写到一半被杀掉时最后一行不完整，去掉它，免得下一条接在后面。"""
    if not path.exists():
        return []
    raw = path.read_bytes()
    whole = raw[: raw.rfind(b"\n") + 1]
    if whole != raw:
        path.write_bytes(whole)
    return [json.loads(line) for line in whole.splitlines()]


class Topic:
    """一份资料的目录。data/topics/编号/ 和 runs/时间-模型/ 用的是同一种格式：

    material.json 选中的页；outline.json 模型给的大纲；topic.json 确认后的主题，与演示数据同格式，
    没生成好的节没有 cards；record.json 生成记录；calls.jsonl 每次调用；questions.jsonl 每道题的每个版本。
    """

    def __init__(self, folder):
        self.folder = Path(folder)
        self.lock = threading.Lock()
        self.material = read_json(self.folder / "material.json")
        self.outline = read_json(self.folder / "outline.json")
        self.data = read_json(self.folder / "topic.json")
        self.calls = read_lines(self.folder / "calls.jsonl")
        self.versions = read_lines(self.folder / "questions.jsonl")

    @classmethod
    def create(cls, folder, source):
        folder.mkdir(parents=True)
        write_json(folder / "material.json", source)
        return cls(folder)

    def append(self, name, entries, entry):
        with self.lock:
            entries.append(entry)
            with open(self.folder / name, "a", encoding="utf-8", newline="\n") as out:
                out.write(json.dumps(entry, ensure_ascii=False) + "\n")

    def log_call(self, entry):
        self.append("calls.jsonl", self.calls, entry)

    def log_version(self, entry):
        self.append("questions.jsonl", self.versions, entry)

    def record(self):
        return generate.summarise(self.material, list(self.calls), list(self.versions), self.data)

    def draw_outline(self, ask):
        try:
            self.outline = generate.make_outline(ask, self.material["texts"])
            write_json(self.folder / "outline.json", self.outline)
        finally:
            write_json(self.folder / "record.json", self.record())

    def confirm(self, chosen):
        """只留下选中的章，写出 topic.json。"""
        chapters = [self.outline["chapters"][i] for i in chosen]
        self.data = {"placeholder": False, "topic": self.outline["topic"], "chapters": chapters}
        write_json(self.folder / "topic.json", self.data)

    def sections(self):
        """[(章-族, 族)]，按大纲顺序。"""
        return [
            (f"{i}-{j}", family)
            for i, chapter in enumerate(self.data["chapters"])
            for j, family in enumerate(chapter["families"])
        ]

    def clear_error(self, key):
        """失败的节改回等待。整个换掉而不在原地删，别的线程可能正在把它写进文件。"""
        i, j = map(int, key.split("-"))
        families = self.data["chapters"][i]["families"]
        families[j] = {name: value for name, value in families[j].items() if name != "error"}

    def build(self, key, ask):
        """生成一节并落盘。没做成时把原因记在这一节的 error 里；接口用不了时抛 llm.Stop，这一节保持等待。"""
        i, j = map(int, key.split("-"))
        chapter = self.data["chapters"][i]
        family = {name: chapter["families"][j][name] for name in ("title", "concepts", "pages")}
        texts = [item for item in self.material["texts"] if item["page"] in family["pages"]]
        batch = 1 + sum(call["purpose"] == "write" and call["section"] == key and not call["retry"] for call in self.calls)
        try:
            family.update(
                generate.make_section(ask, self.log_version, key, batch, self.data["topic"], chapter["title"], family, texts)
            )
        except generate.Failed as failed:
            family["error"] = str(failed)
        finally:
            # 整个换掉，网页那边正在读的旧内容不会变
            chapter["families"][j] = family
            write_json(self.folder / "topic.json", self.data)
            write_json(self.folder / "record.json", self.record())


class Importer:
    """网页上的导入任务。folder 是 data/topics，演示模式给 None。

    同一时间最多处理一份新资料（draft），另有一个线程按 queue 的顺序逐节生成。
    """

    def __init__(self, folder, course):
        self.folder = folder
        self.course = course
        self.lock = threading.Lock()
        self.topics = {}
        self.draft = None
        self.queue = []  # [(主题编号, 章-族)]
        self.working = False
        self.notes = {}  # {主题编号: 中途停下的原因}
        if folder is None:
            return
        folder.mkdir(parents=True, exist_ok=True)
        numbers = sorted(int(path.name) for path in folder.iterdir() if re.fullmatch(r"[1-9]\d*", path.name))
        self.last = numbers[-1] if numbers else 0
        for number in numbers:
            topic = Topic(folder / str(number))
            if topic.data:
                self.topics[number] = topic
                course.add_topic(number, topic.data)
            elif number == self.last and topic.material:
                # 上次停在确认大纲之前
                self.draft = {"stage": "outline" if topic.outline else "read", "topic": topic, "number": number}

    def blocked(self):
        """不能导入的原因，能导入时是 None。"""
        if self.folder is None:
            return DEMO
        return None if llm.api_key() else NO_KEY

    def require(self):
        if reason := self.blocked():
            raise Notice(409, reason)

    # ---- 读资料、出大纲、确认 ----

    def read(self, name, pages, raw):
        self.require()
        try:
            material.parse_pages(pages)
        except material.Unreadable as error:
            raise Notice(400, str(error)) from None
        with self.lock:
            if self.draft and self.draft["stage"] in ("reading", "outlining"):
                raise Notice(409, BUSY)
            draft = self.draft = {"stage": "reading"}
        self.start(draft, "failed", self.run_read, draft, name, pages, raw)
        return self.state()

    def run_read(self, draft, name, pages, raw):
        draft["material"] = material.read(name, raw, pages)
        draft["stage"] = "read"

    def draw_outline(self):
        self.require()
        draft = self.advance("read", "outlining")
        self.start(draft, "read", self.run_outline, draft)
        return self.state()

    def run_outline(self, draft):
        if "topic" not in draft:
            draft["number"] = self.last = self.last + 1
            draft["topic"] = Topic.create(self.folder / str(self.last), draft["material"])
        draft["topic"].draw_outline(llm.Client(draft["topic"].log_call).ask)
        draft["stage"] = "outline"

    def advance(self, stage, following):
        with self.lock:
            if not self.draft or self.draft["stage"] != stage:
                raise Notice(409, "这一步已经做过或者还不能做。请回到首页，再重新打开导入页看现在的状态。")
            self.draft["stage"] = following
            self.draft.pop("error", None)
            return self.draft

    def start(self, draft, fallback, task, *args):
        """在后台线程里做 task。没做成时退回 fallback 这一步，原因放进 error。"""

        def run():
            try:
                task(*args)
            except Exception as error:
                draft["error"] = explain(error)
                draft["stage"] = fallback

        threading.Thread(target=run, daemon=True).start()

    def confirm(self, body):
        self.require()
        chosen = body.get("chapters")
        if set(body) != {"chapters"} or not isinstance(chosen, list) or any(type(i) is not int for i in chosen):
            raise Refused(400, "chapters 要是整数的列表")
        if not chosen:
            raise Notice(400, "至少要留下一章。")
        with self.lock:
            outline = self.draft["topic"].outline if self.draft and self.draft["stage"] == "outline" else None
            if outline and not set(chosen) <= set(range(len(outline["chapters"]))):
                raise Refused(400, "chapters 超出范围")
        draft = self.advance("outline", "confirmed")
        number, topic = draft["number"], draft["topic"]
        topic.confirm(sorted(set(chosen)))
        self.topics[number] = topic
        self.course.add_topic(number, topic.data)
        with self.lock:
            self.draft = None
        self.enqueue(number, [key for key, _ in topic.sections()])
        return self.state()

    # ---- 逐节生成 ----

    def resume(self, body):
        """{"topic": 编号} 接着做没做完的节；{"family": 编号} 重试一节生成失败的。"""
        self.require()
        if set(body) == {"topic"} and type(body["topic"]) is int and body["topic"] in self.topics:
            number = body["topic"]
            keys = [key for key, family in self.topics[number].sections() if "cards" not in family and "error" not in family]
        elif set(body) == {"family"} and isinstance(body["family"], str):
            head, _, wanted = body["family"].partition("-")
            number = int(head) if re.fullmatch(r"\d{1,9}", head) else 0
            topic = self.topics.get(number)
            keys = [key for key, family in topic.sections() if key == wanted and "error" in family] if topic else []
            for key in keys:
                topic.clear_error(key)
        else:
            raise Refused(400, "要 topic 或 family")
        if not keys:
            raise Notice(409, "这里没有要接着生成的内容。")
        self.enqueue(number, keys)
        return self.state()

    def enqueue(self, number, keys):
        with self.lock:
            self.queue += [(number, key) for key in keys if (number, key) not in self.queue]
            self.notes.pop(number, None)
            if not self.working:
                self.working = True
                threading.Thread(target=self.work, daemon=True).start()

    def work(self):
        while True:
            with self.lock:
                if not self.queue:
                    self.working = False
                    return
                # 做完才移出队列，这样正在做的这一节不会被重复排进来
                number, key = self.queue[0]
            topic = self.topics[number]
            self.course.making = f"{number}-{key}"
            stopped = None
            try:
                topic.build(key, llm.Client(topic.log_call).ask)
            except Exception as error:
                stopped = explain(error)
            self.course.rebuild()
            with self.lock:
                self.course.making = None
                self.queue.pop(0)
                if stopped:
                    # 密钥、余额、网络的问题换一节也一样，全部停下，等用户处理好再继续
                    self.notes.update({n: stopped for n in {number, *(n for n, _ in self.queue)}})
                    self.queue.clear()

    # ---- 给网页看的状态 ----

    def state(self):
        message = self.blocked()
        if self.folder is None:
            return {"mode": "demo", "message": message, "record": self.course.topics[0].get("record")}
        if message:
            return {"mode": "nokey", "message": message}
        with self.lock:
            queued = {number for number, _ in self.queue}
            draft = self.draft and dict(self.draft)
            notes = dict(self.notes)
        topics = [
            {
                "id": number,
                "active": number in queued,
                "note": notes.get(number),
                "record": topic.record(),
                **self.course.outline_topic(number),
            }
            for number, topic in reversed(list(self.topics.items()))
        ]
        return {
            "mode": "ready",
            "message": None,
            "model": llm.model_name(),
            "active": bool(queued) or bool(draft and draft["stage"] in ("reading", "outlining", "confirmed")),
            "draft": draft and draft_view(draft),
            "topics": topics,
        }


def draft_view(draft):
    topic = draft.get("topic")
    source = topic.material if topic else draft.get("material")
    outline = topic.outline if topic and draft["stage"] == "outline" else None
    return {
        "stage": draft["stage"],
        "error": draft.get("error"),
        "material": source
        and {
            "name": source["name"],
            "total": source["total"],
            "count": len(source["selected"]),
            "selected": material.format_pages(source["selected"]),
            "empty": material.format_pages(source["empty"]),
            "chars": source["chars"],
        },
        "outline": outline
        and {
            "topic": outline["topic"],
            "chapters": [
                {"title": chapter["title"], "families": [family["title"] for family in chapter["families"]]}
                for chapter in outline["chapters"]
            ],
            "unused": material.format_pages(outline["unused"]),
        },
    }


def explain(error):
    """给用户看的原因。没料到的异常只报类型，位置打印在终端里，内容可能带着密钥，不显示。"""
    if isinstance(error, (material.Unreadable, generate.Failed, llm.Stop)):
        return str(error)
    print(f"程序内部出错：{type(error).__name__}\n" + "".join(traceback.format_tb(error.__traceback__)), flush=True)
    return f"程序内部出错（{type(error).__name__}），细节打印在运行 app.py 的窗口里。"
