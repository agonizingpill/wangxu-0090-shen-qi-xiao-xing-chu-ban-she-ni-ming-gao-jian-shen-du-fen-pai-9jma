"""Blind comparison of two topic models, with answers hidden until publication."""
from fastapi import APIRouter, Depends

from core.access import allow
from core.db import transaction
from core.jobs import enqueue
from domain import blind_trial

router = APIRouter(prefix="/blind-trials", tags=["Blind topic model trial"])


@router.post("", status_code=201)
def create_trial(body: blind_trial.TrialCreate, actor=Depends(allow("admin"))):
    with transaction() as conn:
        return blind_trial.create_trial(conn, body, actor["username"])


@router.post("/{code}/manuscripts", status_code=201)
def add_paper(code: str, body: blind_trial.TrialPaper, _actor=Depends(allow("admin"))):
    with transaction() as conn:
        return blind_trial.add_paper(conn, code, body)


@router.post("/{code}/models", status_code=201)
def add_model(code: str, body: blind_trial.TrialModel, _actor=Depends(allow("admin"))):
    with transaction() as conn:
        return blind_trial.add_model(conn, code, body)


@router.post("/{code}/seal", status_code=201)
def seal(code: str, _actor=Depends(allow("admin"))):
    with transaction() as conn:
        return blind_trial.seal(conn, code)


@router.post("/{code}/labels/{manuscript}", status_code=201)
def label(code: str, manuscript: str, body: blind_trial.LabelIn,
          actor=Depends(allow("operator", "admin"))):
    with transaction() as conn:
        return blind_trial.submit_label(conn, code, manuscript, body, actor["username"])


@router.post("/{code}/adjudications/{manuscript}", status_code=201)
def adjudicate(code: str, manuscript: str, body: blind_trial.AdjudicationIn,
               actor=Depends(allow("operator", "admin"))):
    with transaction() as conn:
        return blind_trial.adjudicate(conn, code, manuscript, body, actor["username"])


@router.get("/{code}/label-sheet")
def label_sheet(code: str, actor=Depends(allow("operator", "admin", "viewer"))):
    with transaction() as conn:
        return blind_trial.label_sheet(conn, code, actor["username"])


@router.post("/{code}/answer-runs", status_code=202)
def collect_answers(code: str, _actor=Depends(allow("operator", "admin"))):
    with transaction() as conn:
        return blind_trial.enqueue_answers(conn, code)


@router.post("/{code}/answer-retries", status_code=202)
def retry_answers(code: str, _actor=Depends(allow("operator", "admin"))):
    with transaction() as conn:
        return blind_trial.retry_failed_answers(conn, code)


@router.get("/{code}/progress")
def progress(code: str, _actor=Depends(allow("operator", "admin", "viewer"))):
    with transaction() as conn:
        return blind_trial.progress(conn, code)


@router.post("/{code}/publish", status_code=201)
def publish(code: str, _actor=Depends(allow("admin"))):
    with transaction() as conn:
        return blind_trial.publish(conn, code)


@router.get("/{code}/results")
def results(code: str, _actor=Depends(allow("operator", "admin", "viewer"))):
    with transaction() as conn:
        return blind_trial.results(conn, code)
