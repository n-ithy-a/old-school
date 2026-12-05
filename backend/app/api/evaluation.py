"""Read aggregate benchmark results for the authenticated workspace."""
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.extraction import Viewer, viewer
from app.db.evaluation import EvalRun
from app.db.session import get_db


router = APIRouter(prefix="/eval", tags=["evaluation"])


@router.get("/runs")
def runs(who: Annotated[Viewer, Depends(viewer)], session: Annotated[Session, Depends(get_db)],
         response: Response, split: Literal["dev", "test"] = "test"):
    response.headers["Cache-Control"] = "no-store"
    if not who.admin:
        raise HTTPException(403, "The scoreboard requires a workspace admin token")
    rows = session.scalars(select(EvalRun).where(
        EvalRun.workspace_id == who.workspace_id, EvalRun.split == split
    ).order_by(EvalRun.created_at.desc(), EvalRun.id).limit(10))
    return {"runs": [{"id": row.id, "created_at": row.created_at, "split": row.split, **row.report} for row in rows]}
