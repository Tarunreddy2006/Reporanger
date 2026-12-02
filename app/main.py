"""FastAPI application factory, lifespan management, and template rendering."""

from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from app.api.routes import router as api_router
from app.core.config import get_settings
from app.core.logging import configure_logging, get_logger
from app.db.base import get_db_manager

BASE_DIR = Path(__file__).resolve().parent.parent
logger = get_logger(__name__)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    """Initialize directories and database tables on startup."""
    settings = get_settings()
    configure_logging(settings.log_level)
    settings.ensure_directories()

    db_manager = get_db_manager()
    if settings.auto_create_tables:
        try:
            db_manager.create_tables()
            logger.info("Database schema verified successfully.")
        except Exception as exc:
            logger.warning(
                "Could not initialize database tables at startup (%s). "
                "Verify PostgreSQL is running and DATABASE_URL is reachable.",
                exc,
            )
    yield
    db_manager.close()


def create_app() -> FastAPI:
    """Construct and configure the FastAPI application."""
    settings = get_settings()
    app = FastAPI(
        title=settings.app_name,
        version=settings.app_version,
        lifespan=lifespan,
    )

    static_dir = BASE_DIR / "static"
    templates_dir = BASE_DIR / "templates"
    static_dir.mkdir(parents=True, exist_ok=True)
    templates_dir.mkdir(parents=True, exist_ok=True)

    app.mount("/static", StaticFiles(directory=str(static_dir)), name="static")
    templates = Jinja2Templates(directory=str(templates_dir))

    app.include_router(api_router)

    @app.get("/", response_class=HTMLResponse)
    async def serve_ui(request: Request):
        return templates.TemplateResponse(
            request=request,
            name="index.html",
            context={"app_name": settings.app_name, "version": settings.app_version},
        )

    return app


app = create_app()
