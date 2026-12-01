"""回归：worker 嵌套事务（保存点）下，出分失败状态必须保留且可重试。"""
import pytest

from domain import blind_trial as bt
from domain import tasks
from tests.conftest import seal_with_two_models


def test_worker_savepoint_keeps_failure_marker(conn, seeded, monkeypatch):
    seal_with_two_models(conn, papers=seeded)
    queued = bt.enqueue_answers(conn, "BT-01")["jobs"][0]
    attempt_id = queued["attempt_id"]
    job_id = queued["job_id"]

    def boom(_algorithm, _rows):
        raise RuntimeError("worker exploded")

    monkeypatch.setattr(bt, "build_model", boom)

    # 模拟 queue_worker.perform_one：外层事务内再开保存点
    with conn.transaction():
        result = tasks.run(conn, "blind_answer", {"attempt_id": attempt_id})
    assert result["status"] == "failed" and result["attempts"] == 1
    row = conn.execute(
        "SELECT status, attempts, last_error FROM blind_answer_attempts WHERE id=?",
        (attempt_id,)).fetchone()
    assert row["status"] == "failed" and row["attempts"] == 1
    assert row["last_error"] == "worker exploded"

    # 任务整体被记为成功（失败已结构化落库，不应让 worker 事务整体回滚）
    job = conn.execute("SELECT status FROM jobs WHERE id=?", (job_id,)).fetchone()
    assert job["status"] in {"queued", "succeeded"}  # 本测试未走 worker 主循环，queued 亦可

    # 重试成功
    monkeypatch.undo()
    retry = bt.retry_failed_answers(conn, "BT-01")
    assert retry["retried"] == 1
    with conn.transaction():
        again = tasks.run(conn, "blind_answer", {"attempt_id": attempt_id})
    assert again["status"] in {"answered", "abstained"} and again["attempts"] == 2
    # 始终只有这一行答卷
    assert conn.execute(
        "SELECT count(*) AS n FROM blind_answer_attempts").fetchone()["n"] == 12
