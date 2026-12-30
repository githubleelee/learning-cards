"""学习记录的 SQLite 存取。掌握度不落库，每次从作答记录重新推算。"""
import json
import sqlite3
import threading
import time

from mastery import replay

SCHEMA = """
CREATE TABLE IF NOT EXISTS answers (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts REAL NOT NULL,
    card TEXT NOT NULL,
    concept TEXT NOT NULL,
    picked INTEGER NOT NULL,
    correct INTEGER NOT NULL,
    origin TEXT NOT NULL,
    UNIQUE (card, origin)
);
CREATE TABLE IF NOT EXISTS practice (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    questions TEXT NOT NULL,
    at INTEGER NOT NULL DEFAULT 0,
    done INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS progress (
    family TEXT PRIMARY KEY,
    card INTEGER NOT NULL DEFAULT 0,
    done INTEGER NOT NULL DEFAULT 0,
    touched REAL NOT NULL
);
"""


class Store:
    def __init__(self, path):
        # 请求在不同线程里处理，共用一个连接，靠锁串行
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.lock = threading.Lock()
        self.db.executescript(SCHEMA)

    def answer(self, card, concept, picked, correct, origin="section", ts=None):
        """同一道题在同一处（节内，或某一组练习）只记第一次，返回记下来的 (picked, correct)。"""
        # 唯一约束挡掉重复点击、断线重试和两个标签页的重复提交
        with self.lock, self.db:
            self.db.execute(
                "INSERT OR IGNORE INTO answers (ts, card, concept, picked, correct, origin) VALUES (?, ?, ?, ?, ?, ?)",
                (time.time() if ts is None else ts, card, concept, picked, correct, origin),
            )
            row = self.db.execute("SELECT picked, correct FROM answers WHERE card = ? AND origin = ?", (card, origin))
            picked, correct = row.fetchone()
            return picked, bool(correct)

    def save_position(self, family, card, ts=None):
        with self.lock, self.db:
            self.db.execute(
                "INSERT INTO progress (family, card, touched) VALUES (?, ?, ?) "
                "ON CONFLICT (family) DO UPDATE SET card = excluded.card, touched = excluded.touched",
                (family, card, time.time() if ts is None else ts),
            )

    def finish(self, family, ts=None):
        with self.lock, self.db:
            self.db.execute(
                "INSERT INTO progress (family, done, touched) VALUES (?, 1, ?) "
                "ON CONFLICT (family) DO UPDATE SET done = 1, touched = excluded.touched",
                (family, time.time() if ts is None else ts),
            )

    def add_practice(self, questions):
        with self.lock, self.db:
            return self.db.execute("INSERT INTO practice (questions) VALUES (?)", (json.dumps(questions),)).lastrowid

    def practice(self, number=None):
        """按组号取练习组，不给组号取最新的一组；没有返回 None。"""
        where, values = ("", ()) if number is None else ("WHERE id = ?", (number,))
        rows = self.query(f"SELECT id, questions, at, done FROM practice {where} ORDER BY id DESC LIMIT 1", values)
        if not rows:
            return None
        number, questions, at, done = rows[0]
        return {"id": number, "questions": json.loads(questions), "at": at, "done": bool(done)}

    def save_practice_position(self, number, at):
        with self.lock, self.db:
            self.db.execute("UPDATE practice SET at = ? WHERE id = ?", (at, number))

    def finish_practice(self, number):
        with self.lock, self.db:
            self.db.execute("UPDATE practice SET done = 1 WHERE id = ?", (number,))

    def query(self, sql, values=()):
        with self.lock:
            return self.db.execute(sql, values).fetchall()

    def progress(self):
        """{族: (停在第几张, 是否学完, 最近一次的时间戳)}"""
        rows = self.query("SELECT family, card, done, touched FROM progress")
        return {family: (card, bool(done), touched) for family, card, done, touched in rows}

    def wrong(self):
        """{答错过的题: (最近一次答错时选的下标, 之后是否又答对过)}，最近答错的在前。"""
        book = {}
        for card, picked, correct in self.query("SELECT card, picked, correct FROM answers ORDER BY ts, id"):
            if not correct:
                book.pop(card, None)  # 重新放进去，字典顺序就是最近一次答错的先后
                book[card] = (picked, False)
            elif card in book:
                book[card] = (book[card][0], True)
        return dict(reversed(book.items()))

    def answered(self, origin):
        """这一处答过的题：{题目编号: (选的下标, 是否答对)}"""
        rows = self.query("SELECT card, picked, correct FROM answers WHERE origin = ?", (origin,))
        return {card: (picked, bool(correct)) for card, picked, correct in rows}

    def counts(self):
        """{题目编号: 答过几次}"""
        return dict(self.query("SELECT card, COUNT(*) FROM answers GROUP BY card"))

    def mastery(self):
        """{概念: (状态, 下次复习的时间戳)}，没答过的概念不在里面。"""
        records = {}
        for concept, *record in self.query("SELECT concept, ts, id, correct FROM answers"):
            records.setdefault(concept, []).append(tuple(record))
        return {concept: replay(items) for concept, items in records.items()}
