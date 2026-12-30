"""掌握度规则：只由选择题对错推算，不碰数据库和网络。照 ToLearn 的 replay_concept 简化。"""
from datetime import date

LADDER = (1, 3, 7, 16, 35)
GROWTH = 2.2


def next_interval(current):
    for step in LADDER:
        if step > current:
            return step
    return current * GROWTH


def replay(records):
    """records 是 (时间戳, 编号, 是否答对)，顺序任意。返回 (状态, 下次复习的时间戳)。"""
    state, streak, interval, due, counted_day = "untouched", 0, 0, None, None
    for ts, _, correct in sorted(records):
        day = date.fromtimestamp(ts)
        if correct:
            # 同一天只算一次进步
            if day != counted_day:
                streak += 1
                interval = next_interval(interval)
                counted_day = day
            if streak >= 2:
                state = "mastered"
            elif state == "untouched":
                state = "learning"
        else:
            # counted_day 不清：当天答错后再答对也不重新计数
            state = "learning" if state == "untouched" else "shaky"
            streak, interval = 0, 0
        due = ts + interval * 86400
    return state, due


def pick_questions(concepts, counts, avoid, rng, size=5):
    """小练习出题。concepts 是 {学过的概念: (下次复习的时间戳, [题目编号])}，
    counts 是每道题答过的次数，avoid 是刚放弃的那一组里的题，rng 是 random.Random。
    """
    # 答错的间隔是 0，复习时间就是作答时间，自然排在前面
    order = sorted(concepts, key=lambda name: (concepts[name][0], rng.random()))
    queues = [sorted(concepts[name][1], key=lambda q: (q in avoid, counts.get(q, 0), rng.random())) for name in order]
    picked = []
    # 一轮一轮地取，同一概念的题不挤在一起
    while len(picked) < size and any(queues):
        for queue in queues:
            if queue and len(picked) < size:
                picked.append(queue.pop(0))
    return picked


def family_state(states):
    if all(state == "untouched" for state in states):
        return "untouched"
    if "shaky" in states:
        return "shaky"
    if all(state == "mastered" for state in states):
        return "mastered"
    return "learning"
