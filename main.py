from app.api.v1 import admin, holiday_calendars, teacher, staff, auth, notifications, student, parent, public_gallery, public_admission_form, public, access_control, operations
from fastapi import FastAPI, Request, Depends
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession
from app.models import Base
from config.database import engine, get_async_db
from fastapi.staticfiles import StaticFiles

# ── Settings validation ────────────────────────────────────────────────
# Importing settings on first load validates SECRET_KEY, SEED_ADMIN_PASSWORD, etc.
# If any required env var is missing, the process exits with a clear message.
from config.settings import CORS_ORIGINS, SECRET_KEY  # noqa: F401 – validate on boot

app = FastAPI(
    title="Generic School Management Backend API",
    description="Backend for Generic School Management System",
)

# ── CORS ───────────────────────────────────────────────────────────────
app.add_middleware(
    CORSMiddleware,
    allow_origins=CORS_ORIGINS,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# ── Global exception handler: never leak internal details ─────────────
@app.exception_handler(Exception)
async def global_exception_handler(request: Request, exc: Exception):
    """Catch-all: return a safe 500 without exposing stack traces or DB errors."""
    # Log the real error server-side (goes to uvicorn stderr)
    print(f"[ERROR] {request.method} {request.url.path}: {exc!r}")
    return JSONResponse(
        status_code=500,
        content={"detail": "An internal server error occurred. Please try again later."},
    )

# ── Routers ────────────────────────────────────────────────────────────
app.include_router(admin.router)
app.include_router(holiday_calendars.router)
app.include_router(access_control.router)
app.include_router(operations.router)
app.include_router(teacher.router)
app.include_router(staff.router)
app.include_router(auth.router)
app.include_router(notifications.router)
app.include_router(student.router)
app.include_router(parent.router)
app.include_router(public_gallery.public_router)
app.include_router(public_admission_form.router)
app.include_router(public.router)


@app.get("/", tags=["API health check"])
async def health_check():
    return {
        "status": "healthy",
        "system": "Generic School Management Backend",
    }


@app.get("/health", tags=["API health check"])
async def health_check_detail(db: AsyncSession = Depends(get_async_db)):
    """Liveness + readiness probe: verifies the API is up AND the database
    connection pool can serve a query. Returns 503 when the DB is unreachable
    so load balancers / orchestrators can take the instance out of rotation."""
    try:
        await db.execute(text("SELECT 1"))
    except Exception:
        return JSONResponse(
            status_code=503,
            content={"status": "unavailable", "database": "disconnected", "system": "Generic School Management Backend"},
        )
    return {
        "status": "healthy",
        "database": "connected",
        "system": "Generic School Management Backend",
    }


# ── Static storage (behind auth for production) ───────────────────────
# In production, reverse-proxy /storage/* and add auth there.
# For dev, mount directly.
app.mount("/storage", StaticFiles(directory="storage"), name="storage")
