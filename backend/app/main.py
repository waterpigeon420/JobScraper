from __future__ import annotations

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api.review import router as review_router


app = FastAPI(title="Job Scout", version="0.1.0")

app.add_middleware(
    CORSMiddleware,
    # Any local dev port: Vite moves to 5174+ when 5173 is already taken.
    allow_origin_regex=r"http://(localhost|127\.0\.0\.1)(:\d+)?",
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.get("/api/health")
async def health() -> dict[str, str]:
    return {"status": "ok"}


app.include_router(review_router, prefix="/api/review", tags=["review"])
