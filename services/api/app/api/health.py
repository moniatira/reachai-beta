"""Health check endpoint."""
import os
from datetime import datetime, timezone
from fastapi import APIRouter

router = APIRouter()


@router.get("/health")
async def health():
    return {
        "status": "ok",
        "service": "reachai-api",
        "version": os.environ.get("GIT_COMMIT", "0.1.0"),
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }
