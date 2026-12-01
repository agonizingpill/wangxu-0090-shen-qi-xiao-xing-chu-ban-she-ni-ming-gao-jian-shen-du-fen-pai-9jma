import json

import pytest

from domain import blind_trial as bt
from core.errors import DomainError
from tests.sqlite_compat import sqlite_transaction

TERMS = {
    "history": "地方旧志 码头沿革 档案年代 口述时序 街史地理",
    "craft": "板夹纺织 器具材料 榫头加工 木工年轮 木材砂纸",
    "education": "学习课堂 课后练习 问题引导 教材进度 教室讲义",
}
ABSTRACTS = {
    "history": "新修码头沿革与地方旧志档案年代的口述时序考证",
    "craft": "传统板夹纺织的榫头加工与木材砂纸器具材料工艺",
    "education": "围绕学习课堂的问题引导与课后练习教材进度安排",
}
EDITOR_A = "editor-li"
EDITOR_B = "editor-zhao"
THIRD = "editor-chen"


@pytest.fixture()
def conn():
    with sqlite_transaction() as c:
        yield c


@pytest.fixture()
def seeded(conn):
    """12 references/topic + 6 trial papers + 1 outside paper + 1 duplicate synopsis."""
    refs = []
    for topic, words in TERMS.items():
        for i in range(12):
            refs.append((f"REF-{topic.upper()}-{i:02}",
                         f"{words} {words.split()[i % 5]} 版本记录 {i}", topic))
    conn.executemany("INSERT INTO topic_references VALUES(?,?,?)", refs)

    papers = []
    for i, topic in enumerate(("history", "craft", "education") * 2):
        code = f"MS-T{i + 1:02}"
        conn.execute("INSERT INTO manuscripts VALUES(?,?,?)",
                     (code, f"匿名题{i}", ABSTRACTS[topic]))
        papers.append(code)
    conn.execute("INSERT INTO manuscripts VALUES(?,?,?)",
                 ("MS-OTHER", "题外稿", ABSTRACTS["history"]))
    # 与测试稿同摘要的参考稿：封板时必须被排除在训练外
    conn.execute("INSERT INTO topic_references VALUES(?,?,?)",
                 ("REF-DUP-01", ABSTRACTS["history"], "history"))
    return papers


def make_trial(conn, code="BT-01"):
    return bt.create_trial(conn, bt.TrialCreate(code=code, name="双模型主题盲测"), "admin-wang")


def seal_with_two_models(conn, code="BT-01", papers=None):
    make_trial(conn, code)
    for ms in papers:
        bt.add_paper(conn, code, bt.TrialPaper(manuscript=ms))
    bt.add_model(conn, code, bt.TrialModel(
        model_key="MODEL-CHAR", algorithm="char_nb", description="字符 2-3gram 朴素贝叶斯"))
    bt.add_model(conn, code, bt.TrialModel(
        model_key="MODEL-WORD", algorithm="word_nb", description="词 1-2gram 朴素贝叶斯"))
    return bt.seal(conn, code)


def label_both(conn, code, papers, labels_a, labels_b):
    for ms, topic in zip(papers, labels_a, strict=True):
        bt.submit_label(conn, code, ms, bt.LabelIn(topic=topic), EDITOR_A)
    for ms, topic in zip(papers, labels_b, strict=True):
        bt.submit_label(conn, code, ms, bt.LabelIn(topic=topic), EDITOR_B)


def run_all_jobs(conn):
    rows = conn.execute(
        "SELECT id FROM jobs WHERE status='queued' ORDER BY id").fetchall()
    for row in rows:
        payload = json.loads(
            conn.execute("SELECT payload FROM jobs WHERE id=?", (row["id"],)).fetchone()["payload"])
        bt.answer_once(conn, payload["attempt_id"])
        conn.execute("UPDATE jobs SET status='succeeded', completed_at=current_timestamp WHERE id=?",
                     (row["id"],))
