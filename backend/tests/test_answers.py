"""模型答卷：公布前隐藏，判不出算错，重试不重复计稿。"""
import pytest

from core.errors import DomainError
from domain import blind_trial as bt
from tests.conftest import label_both, run_all_jobs, seal_with_two_models


def _ready_to_publish(conn, seeded):
    labels = ("history", "craft", "education", "history", "craft", "education")
    label_both(conn, "BT-01", seeded, labels, labels)
    bt.finalize_consensus(conn)
    bt.enqueue_answers(conn, "BT-01")
    run_all_jobs(conn)


def test_answers_are_hidden_until_publication(conn, seeded):
    seal_with_two_models(conn, papers=seeded)
    _ready_to_publish(conn, seeded)
    with pytest.raises(DomainError) as exc:
        bt.results(conn, "BT-01")
    assert exc.value.status == 409 and "hidden" in exc.value.detail

    # 进度接口只给计数，不泄露任何模型答案
    progress = bt.progress(conn, "BT-01")
    assert progress["all_answers_collected"] is True
    assert all("predicted_topic" not in m for m in progress["models"])
    assert all(set(m) == {"model_key", "answer_rows", "completed_answers"}
               for m in progress["models"])


def test_each_manuscript_scored_once_per_model_even_on_retry(conn, seeded):
    seal_with_two_models(conn, papers=seeded)
    first = bt.enqueue_answers(conn, "BT-01")
    assert len(first["jobs"]) == 12  # 2 模型 × 6 稿
    # 再次触发不产生新答卷行、不重复计稿
    second = bt.enqueue_answers(conn, "BT-01")
    assert second["new_attempts"] == 0 and second["jobs"] == []
    rows = conn.execute(
        "SELECT model, count(*) AS n FROM blind_answer_attempts GROUP BY model").fetchall()
    assert {r["n"] for r in rows} == {6}


def test_failed_attempt_can_retry_without_duplicate_row(conn, seeded, monkeypatch):
    seal_with_two_models(conn, papers=seeded)
    bt.enqueue_answers(conn, "BT-01")
    queued = conn.execute(
        "SELECT id FROM blind_answer_attempts WHERE status='queued' ORDER BY id LIMIT 1").fetchone()

    def boom(_algorithm, _rows):
        raise RuntimeError("worker exploded")

    monkeypatch.setattr(bt, "build_model", boom)
    # 失败不再向 worker 抛异常，而是落失败状态后正常返回，保证保存点不回滚
    failed = bt.answer_once(conn, queued["id"])
    assert failed["status"] == "failed" and failed["attempts"] == 1
    assert failed["last_error"] == "worker exploded"

    # 重试入口复用同一答卷行，不新建、不重复计稿
    retry = bt.retry_failed_answers(conn, "BT-01")
    assert retry["retried"] == 1 and retry["jobs"][0]["attempt_id"] == queued["id"]
    assert conn.execute(
        "SELECT count(*) AS n FROM blind_answer_attempts").fetchone()["n"] == 12

    monkeypatch.undo()
    retried = bt.answer_once(conn, queued["id"])
    assert retried["status"] in {"answered", "abstained"} and retried["attempts"] == 2
    assert conn.execute(
        "SELECT count(*) AS n FROM blind_answer_attempts WHERE id=?",
        (queued["id"],)).fetchone()["n"] == 1


def test_retry_is_a_noop_when_nothing_failed(conn, seeded):
    seal_with_two_models(conn, papers=seeded)
    bt.enqueue_answers(conn, "BT-01")
    assert bt.retry_failed_answers(conn, "BT-01")["retried"] == 0
    # 未封板（如已公布）不允许再重试
    labels = ("history", "craft", "education", "history", "craft", "education")
    label_both(conn, "BT-01", seeded, labels, labels)
    bt.finalize_consensus(conn)
    run_all_jobs(conn)
    bt.publish(conn, "BT-01")
    with pytest.raises(DomainError) as exc:
        bt.retry_failed_answers(conn, "BT-01")
    assert "sealed" in exc.value.detail


def test_abstention_counts_as_a_wrong_answer(conn, seeded, monkeypatch):
    seal_with_two_models(conn, papers=seeded)
    bt.enqueue_answers(conn, "BT-01")
    target = conn.execute(
        "SELECT a.id, a.manuscript, m.model_key FROM blind_answer_attempts a"
        " JOIN blind_trial_models m ON m.id=a.model ORDER BY a.id LIMIT 1").fetchone()

    def abstain(_algorithm, _rows):
        class V:
            nnz = 0

        class P:
            def __getitem__(self, _idx):
                return self

            def transform(self, docs):
                return V()

        return P()

    monkeypatch.setattr(bt, "build_model", abstain)
    row = bt.answer_once(conn, target["id"])
    assert row["status"] == "abstained" and row["predicted_topic"] is None

    # 完成全批并发布，判不出的一稿在该模型下计错
    monkeypatch.undo()
    labels = ("history", "craft", "education", "history", "craft", "education")
    label_both(conn, "BT-01", seeded, labels, labels)
    bt.finalize_consensus(conn)
    rest = conn.execute(
        "SELECT id FROM blind_answer_attempts WHERE status='queued' ORDER BY id").fetchall()
    for r in rest:
        bt.answer_once(conn, r["id"])
    bt.publish(conn, "BT-01")
    results = bt.results(conn, "BT-01")
    model = next(m for m in results["models"] if m["model_key"] == target["model_key"])
    flagged = next(a for a in model["answers"] if a["manuscript"] == target["manuscript"])
    assert flagged["status"] == "abstained" and flagged["correct"] is False
    assert model["hits"] == 5 and model["paper_count"] == 6


def test_publish_gate_blocks_incomplete_batch(conn, seeded):
    seal_with_two_models(conn, papers=seeded)
    labels = ("history", "craft", "education", "history", "craft", "education")
    # 只有第一位编辑交卷：主题未齐
    for ms, topic in zip(seeded, labels, strict=True):
        bt.submit_label(conn, "BT-01", ms, bt.LabelIn(topic=topic), "editor-li")
    with pytest.raises(DomainError) as exc:
        bt.publish(conn, "BT-01")
    assert "final topic" in exc.value.detail

    # 第二位编辑再交卷，主题齐了但答卷未收
    for ms, topic in zip(seeded, labels, strict=True):
        bt.submit_label(conn, "BT-01", ms, bt.LabelIn(topic=topic), "editor-zhao")
    bt.finalize_consensus(conn)
    with pytest.raises(DomainError) as exc:  # 答卷未收
        bt.publish(conn, "BT-01")
    assert "answer" in exc.value.detail


def test_published_results_compare_hit_rates_and_reveal_labels(conn, seeded):
    seal_with_two_models(conn, papers=seeded)
    _ready_to_publish(conn, seeded)
    published = bt.publish(conn, "BT-01")
    assert published["status"] == "published"

    results = bt.results(conn, "BT-01")
    keys = [m["model_key"] for m in results["models"]]
    assert keys == ["MODEL-CHAR", "MODEL-WORD"]
    for m in results["models"]:
        assert m["paper_count"] == 6
        assert m["hits"] == sum(1 for a in m["answers"] if a["correct"])
        assert m["hit_rate"] == round(m["hits"] / 6, 6)
        assert m["sample_count"] == 36
        assert all(set(a) == {
            "manuscript", "final_topic", "status", "predicted_topic", "correct", "attempts"}
            for a in m["answers"])

    # 公布后两位编辑的标签同时可见且都保留
    sheet = bt.label_sheet(conn, "BT-01", "editor-li")
    assert all("editor_labels" in p and len(p["editor_labels"]) == 2
               for p in sheet["papers"])


def test_double_publish_rejected(conn, seeded):
    seal_with_two_models(conn, papers=seeded)
    _ready_to_publish(conn, seeded)
    bt.publish(conn, "BT-01")
    with pytest.raises(DomainError) as exc:
        bt.publish(conn, "BT-01")
    assert "already published" in exc.value.detail
