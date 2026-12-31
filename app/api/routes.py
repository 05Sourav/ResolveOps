from fastapi import APIRouter, Depends

from app.config import Settings, get_settings

router = APIRouter()


@router.get("/health", tags=["system"])
def health(settings: Settings = Depends(get_settings)) -> dict[str, str]:  # noqa: B008
    """Lightweight liveness check."""
    return {
        "status": "ok",
        "service": settings.app_name,
        "env": settings.app_env,
    }
