"""Expose blind intake and independent editorial approval."""
from fastapi import APIRouter
from domain import blind_trial_routes, reader_routes, submission_routes

router = APIRouter()
router.include_router(submission_routes.router)
router.include_router(reader_routes.router)
router.include_router(blind_trial_routes.router)
