"""双盲标注：两人标签都保留，交卷前互不可见，分歧交第三人定夺。"""
import pytest

from core.errors import DomainError
from domain import blind_trial as bt
from tests.conftest import EDITOR_A, EDITOR_B, THIRD, label_both, seal_with_two_models


def test_labels_are_kept_and_hidden_from_each_other(conn, seeded):
    seal_with_two_models(conn, papers=seeded)
    bt.submit_label(conn, "BT-01", seeded[0], bt.LabelIn(topic="history"), EDITOR_A)

    # 编辑 B 看不到 A 的标签，只能看到自己尚未提交
    sheet_b = bt.label_sheet(conn, "BT-01", EDITOR_B)
    first = next(p for p in sheet_b["papers"] if p["manuscript"] == seeded[0])
    assert first["my_label"] is None and first["label_count"] == 1
    assert "editor_labels" not in first

    # 编辑 A 只看得到自己的
    sheet_a = bt.label_sheet(conn, "BT-01", EDITOR_A)
    first = next(p for p in sheet_a["papers"] if p["manuscript"] == seeded[0])
    assert first["my_label"] == "history"
    assert "editor_labels" not in first


def test_one_editor_one_label_per_manuscript(conn, seeded):
    seal_with_two_models(conn, papers=seeded)
    bt.submit_label(conn, "BT-01", seeded[0], bt.LabelIn(topic="history"), EDITOR_A)
    with pytest.raises(DomainError) as exc:
        bt.submit_label(conn, "BT-01", seeded[0], bt.LabelIn(topic="craft"), EDITOR_A)
    assert exc.value.status == 409 and "exactly one label" in exc.value.detail


def test_label_for_foreign_manuscript_is_404(conn, seeded):
    seal_with_two_models(conn, papers=seeded)
    with pytest.raises(DomainError) as exc:
        bt.submit_label(conn, "BT-01", "MS-OTHER",
                        bt.LabelIn(topic="history"), EDITOR_A)
    assert exc.value.status == 404


def test_consensus_sets_final_topic_without_adjudication(conn, seeded):
    seal_with_two_models(conn, papers=seeded)
    labels = ("history", "craft", "education", "history", "craft", "education")
    label_both(conn, "BT-01", seeded, labels, labels)
    # 共识在发布前由 finalize_consensus 落定（发布闸门内部也会再跑一次）
    bt.finalize_consensus(conn)
    rows = {r["manuscript"]: r["final_topic"] for r in bt.papers(conn, 1)}
    assert rows == dict(zip(seeded, labels, strict=True))
    assert conn.execute("SELECT count(*) AS n FROM blind_adjudications").fetchone()["n"] == 0


def test_adjudication_requires_both_labels_and_disagreement(conn, seeded):
    seal_with_two_models(conn, papers=seeded)
    bt.submit_label(conn, "BT-01", seeded[0], bt.LabelIn(topic="history"), EDITOR_A)
    with pytest.raises(DomainError) as exc:  # 第二人未交卷
        bt.adjudicate(conn, "BT-01", seeded[0], bt.AdjudicationIn(topic="history"), THIRD)
    assert "Both editors" in exc.value.detail

    bt.submit_label(conn, "BT-01", seeded[0], bt.LabelIn(topic="history"), EDITOR_B)
    with pytest.raises(DomainError) as exc:  # 一致则无需定夺
        bt.adjudicate(conn, "BT-01", seeded[0], bt.AdjudicationIn(topic="history"), THIRD)
    assert "disagreement" in exc.value.detail


def test_third_editor_resolves_disagreement_and_is_recorded(conn, seeded):
    seal_with_two_models(conn, papers=seeded)
    bt.submit_label(conn, "BT-01", seeded[0], bt.LabelIn(topic="history"), EDITOR_A)
    bt.submit_label(conn, "BT-01", seeded[0], bt.LabelIn(topic="craft"), EDITOR_B)

    with pytest.raises(DomainError) as exc:  # 定夺人不能是两位标注者
        bt.adjudicate(conn, "BT-01", seeded[0], bt.AdjudicationIn(topic="craft"), EDITOR_A)
    assert "third editor" in exc.value.detail

    decision = bt.adjudicate(conn, "BT-01", seeded[0],
                             bt.AdjudicationIn(topic="education"), THIRD)
    assert decision["adjudicator"] == THIRD and decision["topic"] == "education"
    paper = conn.execute(
        "SELECT final_topic FROM blind_trial_manuscripts WHERE manuscript=?",
        (seeded[0],)).fetchone()
    assert paper["final_topic"] == "education"
    # 两人的原始标签仍然保留
    kept = conn.execute(
        "SELECT editor, topic FROM blind_editor_labels WHERE manuscript=? ORDER BY editor",
        (seeded[0],)).fetchall()
    assert [(r["editor"], r["topic"]) for r in kept] == [
        (EDITOR_A, "history"), (EDITOR_B, "craft")]


def test_labels_freeze_after_publication(conn, seeded):
    seal_with_two_models(conn, papers=seeded)
    labels = ("history", "craft", "education", "history", "craft", "education")
    label_both(conn, "BT-01", seeded, labels, labels)
    bt.finalize_consensus(conn)
    bt.enqueue_answers(conn, "BT-01")
    from tests.conftest import run_all_jobs
    run_all_jobs(conn)
    bt.publish(conn, "BT-01")
    with pytest.raises(DomainError) as exc:
        bt.submit_label(conn, "BT-01", seeded[0],
                        bt.LabelIn(topic="craft"), THIRD)
    assert "sealed" in exc.value.detail
