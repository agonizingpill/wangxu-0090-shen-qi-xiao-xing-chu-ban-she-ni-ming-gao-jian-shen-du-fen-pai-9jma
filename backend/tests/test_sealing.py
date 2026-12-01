"""封板：稿件/模型/训练样本在开测时冻结，测试稿与同摘要参考稿不进训练。"""
import pytest

from core.errors import DomainError
from domain import blind_trial as bt
from tests.conftest import EDITOR_A, make_trial, seal_with_two_models


def test_seal_snapshots_training_and_excludes_test_and_duplicate(conn, seeded):
    t = seal_with_two_models(conn, papers=seeded)
    assert t["status"] == "sealed" and t["sealed_at"] is not None

    # 37 条参考稿中，与测试稿同摘要的 REF-DUP-01 被排除，留 36 条训练样本
    models = conn.execute("SELECT * FROM blind_trial_models ORDER BY model_key").fetchall()
    assert {m["sample_count"] for m in models} == {36}
    assert len({m["corpus_sha256"] for m in models}) == 1  # 两模型同一冻结语料
    training = conn.execute(
        "SELECT DISTINCT reference FROM blind_trial_training").fetchall()
    refs = {r["reference"] for r in training}
    assert "REF-DUP-01" not in refs
    assert not refs.intersection(seeded)  # 测试稿号绝不进训练
    # 每模型各一份快照
    assert conn.execute("SELECT count(*) AS n FROM blind_trial_training").fetchone()["n"] == 72


def test_seal_requires_exactly_two_distinct_models(conn, seeded):
    make_trial(conn)
    for ms in seeded:
        bt.add_paper(conn, "BT-01", bt.TrialPaper(manuscript=ms))
    bt.add_model(conn, "BT-01", bt.TrialModel(
        model_key="MODEL-1", algorithm="char_nb", description="同算法模型甲"))
    with pytest.raises(DomainError) as exc:
        bt.seal(conn, "BT-01")
    assert exc.value.status == 409 and "two topic models" in exc.value.detail

    bt.add_model(conn, "BT-01", bt.TrialModel(
        model_key="MODEL-2", algorithm="char_nb", description="同算法模型乙"))
    with pytest.raises(DomainError) as exc:
        bt.seal(conn, "BT-01")
    assert "distinct algorithms" in exc.value.detail


def test_seal_needs_minimum_seven_per_topic(conn, seeded):
    # 删掉某主题 6 条，剩 6 条（再扣同摘要的一条则更少），应拒绝封板
    conn.execute(
        "DELETE FROM topic_references WHERE code IN "
        "(SELECT code FROM topic_references WHERE code LIKE 'REF-CRAFT-%' LIMIT 6)")
    with pytest.raises(DomainError) as exc:
        seal_with_two_models(conn, code="BT-02", papers=seeded)
    assert exc.value.status == 409 and "seven" in exc.value.detail


def test_frozen_batch_rejects_later_changes(conn, seeded):
    seal_with_two_models(conn, papers=seeded)
    with pytest.raises(DomainError) as exc:
        bt.add_paper(conn, "BT-01", bt.TrialPaper(manuscript="MS-OTHER"))
    assert "sealed" in exc.value.detail
    with pytest.raises(DomainError) as exc:
        bt.add_model(conn, "BT-01", bt.TrialModel(
            model_key="MODEL-3", algorithm="word_nb", description="封板后加模型"))
    assert "sealed" in exc.value.detail


def test_seal_unknown_manuscript_is_404(conn, seeded):
    make_trial(conn)
    with pytest.raises(DomainError) as exc:
        bt.add_paper(conn, "BT-01", bt.TrialPaper(manuscript="MS-GHOST"))
    assert exc.value.status == 404


def test_unknown_trial_is_404(conn):
    with pytest.raises(DomainError) as exc:
        bt.trial(conn, "NOPE")
    assert exc.value.status == 404


def test_label_before_seal_rejected(conn, seeded):
    make_trial(conn)
    bt.add_paper(conn, "BT-01", bt.TrialPaper(manuscript=seeded[0]))
    with pytest.raises(DomainError) as exc:
        bt.submit_label(conn, "BT-01", seeded[0],
                        bt.LabelIn(topic="history"), EDITOR_A)
    assert "sealed" in exc.value.detail
