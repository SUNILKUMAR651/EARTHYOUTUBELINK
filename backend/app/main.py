from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app.config import get_settings
from app.db.migrations import initialize_database
from app.routes import auth, frames, health, notes, ocr, projects, video, youtube
from app.utils.security_utils import SlidingWindowRateLimiter, redact_sensitive_text

settings = get_settings()
_API_RATE_LIMITER = SlidingWindowRateLimiter()


@asynccontextmanager
async def lifespan(_app: FastAPI):
    initialize_database(get_settings())
    yield


app = FastAPI(
    title=settings.app_name,
    description=(
        "Backend API for BoardVerse AI — an educational lecture video-to-notes "
        "platform that reconstructs whiteboard content chronologically with "
        "confidence scores and user review."
    ),
    version=settings.app_version,
    docs_url="/docs",
    redoc_url="/redoc",
    lifespan=lifespan,
)

# CORS middleware configured from environment variables
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.allowed_origins_list,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.middleware("http")
async def security_and_rate_limit_middleware(request: Request, call_next):
    current_settings = get_settings()
    path = request.url.path
    # Lightweight per-client API rate limit (skip health probe & CORS preflight)
    if (
        request.method != "OPTIONS"
        and path.startswith(current_settings.api_v1_prefix)
        and not path.endswith("/health")
    ):
        client_ip = request.client.host if request.client else "local"
        bucket = "read" if request.method in {"GET", "HEAD"} else "write"
        limit = (
            max(current_settings.api_rate_limit_requests, 1200)
            if bucket == "read"
            else current_settings.api_rate_limit_requests
        )
        allowed, retry_after = _API_RATE_LIMITER.check_and_record(
            f"api:{bucket}:{client_ip}",
            max_attempts=limit,
            window_seconds=current_settings.api_rate_limit_window_seconds,
        )
        if not allowed:
            return JSONResponse(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                content={
                    "error": "Rate Limit Exceeded",
                    "detail": f"Too many API requests. Retry in {retry_after} seconds.",
                    "status_code": status.HTTP_429_TOO_MANY_REQUESTS,
                    "path": path,
                },
                headers={"Retry-After": str(retry_after)},
            )

    response = await call_next(request)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
    response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    return response


@app.exception_handler(HTTPException)
async def http_exception_handler(
    request: Request, exc: HTTPException
) -> JSONResponse:
    detail = redact_sensitive_text(str(exc.detail)) if isinstance(exc.detail, str) else exc.detail
    return JSONResponse(
        status_code=exc.status_code,
        content={
            "error": "HTTP Error",
            "detail": detail,
            "status_code": exc.status_code,
            "path": request.url.path,
        },
        headers=exc.headers,
    )


@app.exception_handler(RequestValidationError)
async def validation_exception_handler(
    request: Request, exc: RequestValidationError
) -> JSONResponse:
    return JSONResponse(
        status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
        content={
            "error": "Validation Error",
            "detail": exc.errors(),
            "status_code": status.HTTP_422_UNPROCESSABLE_ENTITY,
            "path": request.url.path,
        },
    )


@app.exception_handler(Exception)
async def unhandled_exception_handler(
    request: Request, _exc: Exception
) -> JSONResponse:
    return JSONResponse(
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        content={
            "error": "Internal Server Error",
            "detail": "An unexpected server error occurred.",
            "status_code": status.HTTP_500_INTERNAL_SERVER_ERROR,
            "path": request.url.path,
        },
    )


@app.get("/", include_in_schema=False)
async def read_root() -> dict:
    return {
        "status": "running",
        "service": settings.app_name,
        "version": settings.app_version,
        "health_url": f"{settings.api_v1_prefix}/health",
        "docs_url": "/docs",
    }


# Mount API v1 routers
app.include_router(health.router, prefix=settings.api_v1_prefix)
app.include_router(auth.router, prefix=settings.api_v1_prefix)
app.include_router(frames.router, prefix=settings.api_v1_prefix)
app.include_router(ocr.router, prefix=settings.api_v1_prefix)
app.include_router(video.router, prefix=settings.api_v1_prefix)
app.include_router(projects.router, prefix=settings.api_v1_prefix)
app.include_router(youtube.router, prefix=settings.api_v1_prefix)
app.include_router(notes.router, prefix=settings.api_v1_prefix)
