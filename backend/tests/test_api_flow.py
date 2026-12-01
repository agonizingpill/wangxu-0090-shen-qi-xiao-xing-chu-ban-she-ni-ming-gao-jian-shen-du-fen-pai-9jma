"""HTTP 端到端：角色权限、双盲可见性与公布闸门（SQLite 内存库替身）。"""
import contextlib
import json

import pytest
from fastapi.testclient import TestClient

import core.db as db
from domain import blind_trial as bt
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


@pytest.fixture()
def client(monkeypatch):
    holder = {}

    @contextlib.contextmanager
    def fake_transaction():
        yield holder["tx"]

    monkeypatch.setattr(db, "transaction", fake_transaction)
    # 路由模块以 from core.db import transaction 引用，需同步替换
    import domain.blind_trial_routes as br
    import domain.submission_routes as sr
    import core.jobs as jobs
    monkeypatch.setattr(br, "transaction", fake_transaction)
    monkeypatch.setattr(sr, "transaction", fake_transaction)
    monkeypatch.setattr(jobs, "transaction", fake_transaction)

    with sqlite_transaction() as conn:
        holder["tx"] = conn
        refs = []
        for topic, words in TERMS.items():
            for i in range(12):
                refs.append((f"REF-{topic.upper()}-{i:02}",
                             f"{words} {words.split()[i % 5]} 版本记录 {i}", topic))
        conn.executemany("INSERT INTO topic_references VALUES(?,?,?)", refs)
        for i, topic in enumerate(("history", "craft") * 2):
            conn.execute("INSERT INTO manuscripts VALUES(?,?,?)",
                         (f"MS-T{i+1:02}", f"匿名题{i}", ABSTRACTS[topic]))
        # 造三个用户（绕过口令哈希，直接给可用记录）
        for name, role in (("admin-wang", "admin"), ("op-li", "operator"), ("view-min", "viewer")):
            conn.execute("INSERT INTO users(username,password,role) VALUES(?,?,?)",
                         (name, "x", role))

        # 绕过 JWT：用 dependency_overrides 替换 access.identity
        import core.access as access
        from main import app
        from fastapi import Request

        def fake_identity(request: Request):
            username = request.headers.get("x-test-user")
            row = conn.execute(
                "SELECT id, username, role FROM users WHERE username=? AND active=1",
                (username,)).fetchone()
            if row is None:
                from core.errors import DomainError
                raise DomainError(401, "test auth failed")
            request.state.actor = row["username"]
            return row

        app.dependency_overrides[access.identity] = fake_identity

        import domain.blind_trial_routes as brt
        for route in brt.router.routes:
            route.dependant.dependencies  # ensure built
        yield TestClient(app), conn
        app.dependency_overrides.clear()


def auth(headers_user):
    return {"x-test-user": headers_user}


def _seal(client):
    c, _ = client
    r = c.post("/blind-trials", json={"code": "BT-01", "name": "双模型盲测批次"}, headers=auth("admin-wang"))
    assert r.status_code == 201
    for ms in ("MS-T01", "MS-T02", "MS-T03", "MS-T04"):
        assert c.post(f"/blind-trials/BT-01/manuscripts",
                      json={"manuscript": ms}, headers=auth("admin-wang")).status_code == 201
    assert c.post("/blind-trials/BT-01/models",
                  json={"model_key": "MODEL-CHAR", "algorithm": "char_nb",
                        "description": "字符模型"}, headers=auth("admin-wang")).status_code == 201
    assert c.post("/blind-trials/BT-01/models",
                  json={"model_key": "MODEL-WORD", "algorithm": "word_nb",
                        "description": "词项模型"}, headers=auth("admin-wang")).status_code == 201
    r = c.post("/blind-trials/BT-01/seal", headers=auth("admin-wang"))
    assert r.status_code == 201 and r.json()["status"] == "sealed"


def test_roles_and_full_blind_flow(client):
    c, conn = client

    # viewer 不能建批次
    r = c.post("/blind-trials", json={"code": "BT-99", "name": "无权批次"}, headers=auth("view-min"))
    assert r.status_code == 403
    # 未认证
    assert c.post("/blind-trials", json={"code": "BT-99", "name": "无权批次"}).status_code == 401

    _seal(client)

    # operator 可以标注；两位编辑互不可见
    labels = {"MS-T01": "history", "MS-T02": "craft",
              "MS-T03": "history", "MS-T04": "craft"}
    for ms, topic in labels.items():
        assert c.post(f"/blind-trials/BT-01/labels/{ms}",
                      json={"topic": topic}, headers=auth("op-li")).status_code == 201
    sheet = c.get("/blind-trials/BT-01/label-sheet", headers=auth("view-min")).json()
    assert all("editor_labels" not in p for p in sheet["papers"])
    assert sum(p["label_count"] for p in sheet["papers"]) == 4  # viewer 只看到计数

    # 第二位编辑：T01 分歧、T02 分歧、其余一致
    second = {"MS-T01": "craft", "MS-T02": "history",
              "MS-T03": "history", "MS-T04": "craft"}
    for ms, topic in second.items():
        c.post(f"/blind-trials/BT-01/labels/{ms}",
               json={"topic": topic}, headers=auth("admin-wang"))

    # 分歧稿交第三人（view-min 无操作权限 -> 403；用 operator 身份的第三位编辑）
    conn.execute("INSERT INTO users(username,password,role) VALUES(?,?,?)",
                 ("op-chen", "x", "operator"))
    r = c.post("/blind-trials/BT-01/adjudications/MS-T01",
               json={"topic": "history"}, headers=auth("op-chen"))
    assert r.status_code == 201 and r.json()["adjudicator"] == "op-chen"
    c.post("/blind-trials/BT-01/adjudications/MS-T02",
           json={"topic": "craft"}, headers=auth("op-chen"))

    # 收齐两套答卷并由 worker 同步出分
    r = c.post("/blind-trials/BT-01/answer-runs", headers=auth("op-li"))
    assert r.status_code == 202 and len(r.json()["jobs"]) == 8
    for job in conn.execute("SELECT payload FROM jobs WHERE kind='blind_answer'").fetchall():
        bt.answer_once(conn, json.loads(job["payload"])["attempt_id"])

    # 公布前结果接口拒绝
    assert c.get("/blind-trials/BT-01/results", headers=auth("view-min")).status_code == 409
    progress = c.get("/blind-trials/BT-01/progress", headers=auth("view-min")).json()
    assert progress["all_answers_collected"] is True
    assert progress["all_topics_set"] is True

    # operator 无权发布
    assert c.post("/blind-trials/BT-01/publish", headers=auth("op-li")).status_code == 403
    assert c.post("/blind-trials/BT-01/publish", headers=auth("admin-wang")).status_code == 201

    # 公布后命中率对照与双标签同时可见
    results = c.get("/blind-trials/BT-01/results", headers=auth("view-min")).json()
    assert [m["model_key"] for m in results["models"]] == ["MODEL-CHAR", "MODEL-WORD"]
    for m in results["models"]:
        assert m["paper_count"] == 4
        assert m["hits"] == sum(a["correct"] for a in m["answers"])
        assert all(a["status"] in {"answered", "abstained"} for a in m["answers"])
    sheet = c.get("/blind-trials/BT-01/label-sheet", headers=auth("view-min")).json()
    assert all(len(p["editor_labels"]) == 2 for p in sheet["papers"])
    adjudicated = next(p for p in sheet["papers"] if p["manuscript"] == "MS-T01")
    assert adjudicated["final_topic"] == "history"
    assert adjudicated["adjudication"]["adjudicator"] == "op-chen"
