"""Use only anonymous synopsis evidence in the topical worker."""
from core.errors import DomainError
from domain import blind_trial
from domain.topic_model import screen


def run(conn, kind, payload):
    if kind == "blind_topic":
        return screen(conn, payload["code"])
    if kind == "blind_answer":
        return blind_trial.answer_once(conn, payload["attempt_id"])
    raise DomainError(422, "Unknown editorial fit task")
