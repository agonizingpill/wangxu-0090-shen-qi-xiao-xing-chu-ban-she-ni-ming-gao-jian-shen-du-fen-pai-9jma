"""Two-model blind topic trial: frozen corpus, dual-blind labels, sealed answers."""
from collections import Counter
from hashlib import sha256
import json
from typing import Literal

from pydantic import BaseModel, Field
from psycopg.types.json import Jsonb
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.naive_bayes import MultinomialNB
from sklearn.pipeline import make_pipeline

from core.errors import DomainError
from domain import catalog

Topic = Literal["history", "craft", "education"]
MIN_PER_TOPIC = 7


class TrialCreate(BaseModel):
    code: str = Field(pattern=catalog.Code)
    name: str = Field(min_length=4, max_length=120)


class TrialPaper(BaseModel):
    manuscript: str = Field(pattern=catalog.Code)


class TrialModel(BaseModel):
    model_key: str = Field(pattern=catalog.Code)
    algorithm: Literal["char_nb", "word_nb"]
    description: str = Field(min_length=4, max_length=200)


class LabelIn(BaseModel):
    topic: Topic


class AdjudicationIn(BaseModel):
    topic: Topic


# ---------- 读取辅助 ----------

def trial(conn, code, *, lock=False):
    row = conn.execute(
        "SELECT * FROM blind_trials WHERE code=%s" + (" FOR UPDATE" if lock else ""),
        (code,),
    ).fetchone()
    if row is None:
        raise DomainError(404, "Blind trial not found")
    return row


def trial_by_id(conn, trial_id, *, lock=False):
    row = conn.execute(
        "SELECT * FROM blind_trials WHERE id=%s" + (" FOR UPDATE" if lock else ""),
        (trial_id,),
    ).fetchone()
    if row is None:
        raise DomainError(404, "Blind trial not found")
    return row


def model_row(conn, model_id, *, lock=False):
    row = conn.execute(
        "SELECT * FROM blind_trial_models WHERE id=%s" + (" FOR UPDATE" if lock else ""),
        (model_id,),
    ).fetchone()
    if row is None:
        raise DomainError(404, "Blind trial model not found")
    return row


def model_by_key(conn, trial_id, key):
    row = conn.execute(
        "SELECT * FROM blind_trial_models WHERE trial=%s AND model_key=%s",
        (trial_id, key),
    ).fetchone()
    if row is None:
        raise DomainError(404, "Trial model not found")
    return row


def papers(conn, trial_id):
    return conn.execute(
        "SELECT manuscript, final_topic FROM blind_trial_manuscripts WHERE trial=%s ORDER BY manuscript",
        (trial_id,),
    ).fetchall()


def editors(conn, trial_id):
    return {
        r["editor"]
        for r in conn.execute(
            "SELECT DISTINCT editor FROM blind_editor_labels WHERE trial=%s", (trial_id,)
        ).fetchall()
    }


def label_map(conn, trial_id, manuscript):
    return {
        r["editor"]: r["topic"]
        for r in conn.execute(
            "SELECT editor, topic FROM blind_editor_labels WHERE trial=%s AND manuscript=%s",
            (trial_id, manuscript),
        ).fetchall()
    }


# ---------- 批次冻结 ----------

def create_trial(conn, body, actor):
    return conn.execute(
        "INSERT INTO blind_trials(code,name,created_by) VALUES(%s,%s,%s) RETURNING *",
        (body.code, body.name, actor),
    ).fetchone()


def add_paper(conn, code, body):
    t = trial(conn, code, lock=True)
    if t["status"] != "setup":
        raise DomainError(409, "Trial is sealed; its papers are fixed")
    catalog.manuscript(conn, body.manuscript)
    return conn.execute(
        "INSERT INTO blind_trial_manuscripts(trial,manuscript) VALUES(%s,%s) RETURNING *",
        (t["id"], body.manuscript),
    ).fetchone()


def add_model(conn, code, body):
    t = trial(conn, code, lock=True)
    if t["status"] != "setup":
        raise DomainError(409, "Trial is sealed; its model roster is fixed")
    return conn.execute(
        "INSERT INTO blind_trial_models(trial,model_key,algorithm,description,corpus_sha256,sample_count)"
        " VALUES(%s,%s,%s,%s,'',0) RETURNING *",
        (t["id"], body.model_key, body.algorithm, body.description),
    ).fetchone()


def _training_rows(conn):
    return conn.execute(
        "SELECT code, synopsis, topic FROM topic_references ORDER BY code"
    ).fetchall()


def seal(conn, code):
    """Lock papers, models and the training snapshot; exclude test and duplicate synopses."""
    t = trial(conn, code, lock=True)
    if t["status"] != "setup":
        raise DomainError(409, "Only a setup trial can be sealed")
    trial_papers = papers(conn, t["id"])
    if len(trial_papers) < 1:
        raise DomainError(409, "Seal requires at least one test manuscript")
    models = conn.execute(
        "SELECT * FROM blind_trial_models WHERE trial=%s ORDER BY model_key", (t["id"],)
    ).fetchall()
    if len(models) != 2:
        raise DomainError(409, "Seal requires exactly two topic models under comparison")
    if len({m["algorithm"] for m in models}) != 2:
        raise DomainError(409, "The two models must use distinct algorithms")

    test_codes = {p["manuscript"] for p in trial_papers}
    test_abstracts = {
        r["abstract"]
        for r in conn.execute(
            "SELECT abstract FROM manuscripts WHERE code = ANY(%s)", (list(test_codes),)
        ).fetchall()
    }
    references = _training_rows(conn)
    eligible = [
        r for r in references
        if r["code"] not in test_codes and r["synopsis"] not in test_abstracts
    ]
    counts = Counter(r["topic"] for r in eligible)
    if len(counts) < 2 or min(counts.values()) < MIN_PER_TOPIC:
        raise DomainError(409, "Each topic needs at least seven eligible training references")

    digest = sha256(
        json.dumps(
            [dict(r) for r in eligible], sort_keys=True, ensure_ascii=False, default=str
        ).encode()
    ).hexdigest()
    for m in models:
        conn.execute(
            "UPDATE blind_trial_models SET corpus_sha256=%s, sample_count=%s WHERE id=%s",
            (digest, len(eligible), m["id"]),
        )
        conn.executemany(
            "INSERT INTO blind_trial_training(trial,model,reference,topic,synopsis)"
            " VALUES(%s,%s,%s,%s,%s)",
            [(t["id"], m["id"], r["code"], r["topic"], r["synopsis"]) for r in eligible],
        )
    return conn.execute(
        "UPDATE blind_trials SET status='sealed', sealed_at=now() WHERE id=%s RETURNING *",
        (t["id"],),
    ).fetchone()


# ---------- 双盲编辑标注 ----------

def submit_label(conn, code, manuscript, body, actor):
    t = trial(conn, code, lock=True)
    if t["status"] != "sealed":
        raise DomainError(409, "Labels are accepted only while the trial is sealed")
    owned = conn.execute(
        "SELECT 1 FROM blind_trial_manuscripts WHERE trial=%s AND manuscript=%s",
        (t["id"], manuscript),
    ).fetchone()
    if owned is None:
        raise DomainError(404, "Manuscript is not part of this blind trial")
    existing = conn.execute(
        "SELECT id FROM blind_editor_labels WHERE trial=%s AND manuscript=%s AND editor=%s",
        (t["id"], manuscript, actor),
    ).fetchone()
    if existing is not None:
        raise DomainError(409, "An editor may submit exactly one label per manuscript")
    return conn.execute(
        "INSERT INTO blind_editor_labels(trial,manuscript,editor,topic) VALUES(%s,%s,%s,%s) RETURNING *",
        (t["id"], manuscript, actor, body.topic),
    ).fetchone()


def adjudicate(conn, code, manuscript, body, actor):
    t = trial(conn, code, lock=True)
    if t["status"] != "sealed":
        raise DomainError(409, "Adjudication is accepted only while the trial is sealed")
    paper = conn.execute(
        "SELECT * FROM blind_trial_manuscripts WHERE trial=%s AND manuscript=%s FOR UPDATE",
        (t["id"], manuscript),
    ).fetchone()
    if paper is None:
        raise DomainError(404, "Manuscript is not part of this blind trial")
    labels = label_map(conn, t["id"], manuscript)
    if len(labels) != 2:
        raise DomainError(409, "Both editors must label the manuscript before adjudication")
    if len(set(labels.values())) < 2:
        raise DomainError(409, "Adjudication is only for disagreements")
    if actor in labels:
        raise DomainError(409, "The adjudicator must be a third editor outside the two labellers")
    conn.execute(
        "INSERT INTO blind_adjudications(trial,manuscript,topic,adjudicator)"
        " VALUES(%s,%s,%s,%s) ON CONFLICT (trial,manuscript) DO UPDATE SET"
        " topic=EXCLUDED.topic, adjudicator=EXCLUDED.adjudicator, decided_at=now()",
        (t["id"], manuscript, body.topic, actor),
    )
    conn.execute(
        "UPDATE blind_trial_manuscripts SET final_topic=%s WHERE trial=%s AND manuscript=%s",
        (body.topic, t["id"], manuscript),
    )
    return conn.execute(
        "SELECT * FROM blind_adjudications WHERE trial=%s AND manuscript=%s",
        (t["id"], manuscript),
    ).fetchone()


def finalize_consensus(conn):
    """Set final topics for every manuscript whose two editors agreed."""
    conn.execute(
        """
        UPDATE blind_trial_manuscripts
           SET final_topic = (
                SELECT min(l.topic)
                  FROM blind_editor_labels l
                 WHERE l.trial = blind_trial_manuscripts.trial
                   AND l.manuscript = blind_trial_manuscripts.manuscript
                 GROUP BY l.trial, l.manuscript
                HAVING count(*) = 2 AND count(DISTINCT l.topic) = 1
            )
         WHERE final_topic IS NULL
           AND EXISTS (
                SELECT 1
                  FROM blind_editor_labels l
                 WHERE l.trial = blind_trial_manuscripts.trial
                   AND l.manuscript = blind_trial_manuscripts.manuscript
                 GROUP BY l.trial, l.manuscript
                HAVING count(*) = 2 AND count(DISTINCT l.topic) = 1
            )
        """
    )


def _paper_view(conn, t, row, actor):
    labels = label_map(conn, t["id"], row["manuscript"])
    own = labels.get(actor)
    view = {
        "manuscript": row["manuscript"],
        "final_topic": row["final_topic"],
        "my_label": own,
        "label_count": len(labels),
        "i_submitted": own is not None,
    }
    if t["status"] == "published":
        view["editor_labels"] = labels
        view["adjudication"] = conn.execute(
            "SELECT topic, adjudicator, decided_at FROM blind_adjudications"
            " WHERE trial=%s AND manuscript=%s",
            (t["id"], row["manuscript"]),
        ).fetchone()
    return view


def label_sheet(conn, code, actor):
    """Each editor sees only their own label until publication."""
    t = trial(conn, code)
    return {
        "trial": t["code"],
        "status": t["status"],
        "papers": [_paper_view(conn, t, row, actor) for row in papers(conn, t["id"])],
    }


# ---------- 模型答卷 ----------

def enqueue_answers(conn, code):
    t = trial(conn, code, lock=True)
    if t["status"] != "sealed":
        raise DomainError(409, "Answers can only be collected for a sealed trial")
    trial_papers = papers(conn, t["id"])
    models = conn.execute(
        "SELECT id FROM blind_trial_models WHERE trial=%s ORDER BY id", (t["id"],)
    ).fetchall()
    jobs = []
    for m in models:
        for p in trial_papers:
            attempt = conn.execute(
                "INSERT INTO blind_answer_attempts(model,manuscript,status) VALUES(%s,%s,'queued')"
                " ON CONFLICT (model,manuscript) DO NOTHING RETURNING id",
                (m["id"], p["manuscript"]),
            ).fetchone()
            if attempt is None:  # 重试不重复计稿：沿用既有答卷行，不再新建任务
                continue
            job = conn.execute(
                "INSERT INTO jobs(kind,payload) VALUES('blind_answer',%s)"
                " RETURNING id, kind, status",
                (Jsonb({"attempt_id": attempt["id"]}),),
            ).fetchone()
            jobs.append({"attempt_id": attempt["id"], "job_id": job["id"]})
    return {"trial": code, "new_attempts": len(jobs), "jobs": jobs, "status": "sealed"}


def _word_tokens(text):
    """无空格中文用二字滑窗成词，再按空白切分普通词。"""
    tokens = text.split()
    out = []
    for token in tokens:
        if any("一" <= ch <= "鿿" for ch in token):
            out.append(token)
            out.extend(token[i:i + 2] for i in range(len(token) - 1))
        else:
            out.append(token)
    return out


def build_model(algorithm, rows):
    if algorithm == "char_nb":
        vectorizer = TfidfVectorizer(
            analyzer="char", ngram_range=(2, 3), sublinear_tf=True
        )
    else:
        vectorizer = TfidfVectorizer(
            analyzer=_word_tokens, token_pattern=None, sublinear_tf=True
        )
    return make_pipeline(vectorizer, MultinomialNB(alpha=0.08)).fit(
        [r["synopsis"] for r in rows], [r["topic"] for r in rows]
    )


def answer_once(conn, attempt_id):
    """Score one row. Failure increments the attempt counter but never creates a second row."""
    attempt = conn.execute(
        "SELECT * FROM blind_answer_attempts WHERE id=%s FOR UPDATE", (attempt_id,)
    ).fetchone()
    if attempt is None:
        raise DomainError(404, "Answer attempt not found")
    if attempt["status"] in {"answered", "abstained"}:
        return attempt
    m = model_row(conn, attempt["model"])
    t = trial_by_id(conn, m["trial"])
    paper = catalog.manuscript(conn, attempt["manuscript"])
    training = conn.execute(
        "SELECT synopsis, topic FROM blind_trial_training WHERE model=%s ORDER BY reference",
        (m["id"],),
    ).fetchall()
    try:
        pipeline = build_model(m["algorithm"], training)
        matrix = pipeline[0].transform([paper["abstract"]])
        if not matrix.nnz:
            status, predicted, detail, error = (
                "abstained", None, {"reason": "no_supported_terms"}, None,
            )
        else:
            probs = pipeline[-1].predict_proba(matrix)[0]
            ranked = sorted(
                (
                    {"topic": str(label), "probability": round(float(value), 6)}
                    for label, value in zip(pipeline.classes_, probs, strict=True)
                ),
                key=lambda r: (-r["probability"], r["topic"]),
            )
            if ranked[0]["probability"] < 0.5:
                status, predicted, detail = "abstained", None, {
                    "reason": "below_confidence", "ranked": ranked,
                }
            else:
                status, predicted, detail = "answered", ranked[0]["topic"], {"ranked": ranked}
            error = None
    except Exception as exc:  # 出分失败：记一次失败后正常返回，允许后续重试，同一稿不重复计
        return conn.execute(
            "UPDATE blind_answer_attempts SET status='failed', attempts=attempts+1,"
            " last_error=%s, updated_at=now() WHERE id=%s RETURNING *",
            (str(exc)[:200], attempt_id),
        ).fetchone()
    conn.execute(
        "UPDATE blind_answer_attempts SET status=%s, predicted_topic=%s, detail=%s,"
        " attempts=attempts+1, last_error=%s, updated_at=now() WHERE id=%s",
        (status, predicted, Jsonb(detail), error, attempt_id),
    )
    return conn.execute(
        "SELECT * FROM blind_answer_attempts WHERE id=%s", (attempt_id,)
    ).fetchone()


def retry_failed_answers(conn, code):
    """重新入队出分失败的答卷；复用原答卷行，不新建、不重复计稿。"""
    t = trial(conn, code, lock=True)
    if t["status"] != "sealed":
        raise DomainError(409, "Retries are accepted only while the trial is sealed")
    failed = conn.execute(
        "SELECT a.id FROM blind_answer_attempts a"
        " JOIN blind_trial_models m ON m.id=a.model"
        " WHERE m.trial=%s AND a.status='failed' ORDER BY a.id FOR UPDATE",
        (t["id"],),
    ).fetchall()
    jobs = []
    for row in failed:
        conn.execute(
            "UPDATE blind_answer_attempts SET status='queued', updated_at=now() WHERE id=%s",
            (row["id"],),
        )
        job = conn.execute(
            "INSERT INTO jobs(kind,payload) VALUES('blind_answer',%s)"
            " RETURNING id, kind, status",
            (Jsonb({"attempt_id": row["id"]}),),
        ).fetchone()
        jobs.append({"attempt_id": row["id"], "job_id": job["id"]})
    return {"trial": code, "retried": len(jobs), "jobs": jobs, "status": "sealed"}


# ---------- 公布闸门与对照结果 ----------

def _completion(conn, trial_id):
    trial_papers = papers(conn, trial_id)
    total = len(trial_papers)
    finalised = sum(1 for p in trial_papers if p["final_topic"] is not None)
    model_rows_ = conn.execute(
        "SELECT m.id, m.model_key, count(a.id) AS rows, "
        "count(*) FILTER (WHERE a.status IN ('answered','abstained')) AS done "
        "FROM blind_trial_models m LEFT JOIN blind_answer_attempts a ON a.model=m.id "
        "WHERE m.trial=%s GROUP BY m.id, m.model_key ORDER BY m.model_key",
        (trial_id,),
    ).fetchall()
    answers_ready = total > 0 and all(r["done"] == total for r in model_rows_)
    return total, finalised, model_rows_, answers_ready


def progress(conn, code):
    t = trial(conn, code)
    if t["status"] == "sealed":
        # 共识稿可自动定标；分歧稿仍需第三人裁定，这里只推进无争议部分
        finalize_consensus(conn)
    total, finalised, model_rows_, answers_ready = _completion(conn, t["id"])
    return {
        "trial": t["code"],
        "status": t["status"],
        "paper_count": total,
        "finalised_count": finalised,
        "all_topics_set": total > 0 and finalised == total,
        "models": [
            {
                "model_key": r["model_key"],
                "answer_rows": r["rows"],
                "completed_answers": r["done"],
            }
            for r in model_rows_
        ],
        "all_answers_collected": answers_ready,
    }


def publish(conn, code):
    t = trial(conn, code, lock=True)
    if t["status"] == "published":
        raise DomainError(409, "Trial results are already published")
    if t["status"] != "sealed":
        raise DomainError(409, "Only a sealed trial can be published")
    finalize_consensus(conn)
    total, finalised, model_rows_, answers_ready = _completion(conn, t["id"])
    if total == 0:
        raise DomainError(409, "Cannot publish a trial without test manuscripts")
    if finalised != total:
        raise DomainError(409, "Every manuscript needs a final topic before publication")
    if not answers_ready:
        raise DomainError(409, "Both models must have an answer (including abstentions) for every manuscript")
    return conn.execute(
        "UPDATE blind_trials SET status='published', published_at=now() WHERE id=%s RETURNING *",
        (t["id"],),
    ).fetchone()


def results(conn, code):
    """Model answers are exposed only after publication; abstentions count as misses."""
    t = trial(conn, code)
    if t["status"] != "published":
        raise DomainError(409, "Results stay hidden until the whole batch is published")
    final = {
        r["manuscript"]: r["final_topic"]
        for r in papers(conn, t["id"])
    }
    out = []
    for m in conn.execute(
        "SELECT * FROM blind_trial_models WHERE trial=%s ORDER BY model_key", (t["id"],)
    ).fetchall():
        attempts = conn.execute(
            "SELECT * FROM blind_answer_attempts WHERE model=%s ORDER BY manuscript", (m["id"],)
        ).fetchall()
        scored = []
        hits = 0
        for a in attempts:
            correct = a["status"] == "answered" and a["predicted_topic"] == final[a["manuscript"]]
            hits += int(correct)
            scored.append({
                "manuscript": a["manuscript"],
                "final_topic": final[a["manuscript"]],
                "status": a["status"],
                "predicted_topic": a["predicted_topic"],
                "correct": correct,
                "attempts": a["attempts"],
            })
        n = len(attempts)
        out.append({
            "model_key": m["model_key"],
            "algorithm": m["algorithm"],
            "description": m["description"],
            "corpus_sha256": m["corpus_sha256"],
            "sample_count": m["sample_count"],
            "paper_count": n,
            "hits": hits,
            "hit_rate": round(hits / n, 6) if n else None,
            "answers": scored,
        })
    return {"trial": t["code"], "published_at": t["published_at"], "models": out}
