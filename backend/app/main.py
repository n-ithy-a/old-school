from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from app.api.analogy import router as analogy_router
from app.api.ask import router as ask_router
from app.api.evaluation import router as evaluation_router
from app.api.extraction import router as extraction_router
from app.api.github_webhook import router as github_webhook_router
from app.api.github_issues import router as github_issues_router
from app.api.dashboard import router as dashboard_router
from app.api.decisions import router as decisions_router
from app.api.monitor import router as monitor_router
from app.api.onboarding import router as onboarding_router
from app.api.sources import router as sources_router
from app.config import get_settings
from app.db.session import engine

app = FastAPI(title="Echo API", version="0.1.0")
app.add_middleware(
    CORSMiddleware,
    allow_origins=[get_settings().echo_review_origin],
    allow_methods=["GET", "PATCH", "POST", "DELETE"],
    allow_headers=["Authorization", "Content-Type"],
)
app.include_router(extraction_router)
app.include_router(ask_router)
app.include_router(evaluation_router)
app.include_router(monitor_router)
app.include_router(decisions_router)
app.include_router(dashboard_router)
app.include_router(onboarding_router)
app.include_router(sources_router)
app.include_router(analogy_router)
app.include_router(github_webhook_router)
app.include_router(github_issues_router)


@app.get("/health")
def health() -> dict[str, str]:
    try:
        with engine.connect() as connection:
            connection.execute(text("SELECT 1"))
    except SQLAlchemyError:
        return JSONResponse(status_code=503, content={"status": "degraded", "database": "unavailable"})
    return {"status": "ok", "database": "ok"}


@app.get("/health/llm")
def llm_health() -> dict:
    from app.llm.groq import status_snapshot

    settings = get_settings()
    status = status_snapshot()
    state = status["state"]
    if settings.provider != "groq":
        state = "offline"
    elif state == "unknown":
        state = "offline"
    return {"provider": settings.provider, "state": state, "model": status["model"],
            "at": status["at"], "limits": status["limits"]}

