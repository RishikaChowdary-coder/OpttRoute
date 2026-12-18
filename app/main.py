from pathlib import Path

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.auth import create_access_token, current_user, get_db, require_roles, verify_password
from app.config import settings
from app.models import User
from app.operations import router as operations_router
from app.planning import router as planning_router
from app.rider import customer_router, router as rider_router
from app.schemas import HealthView, TokenRequest, TokenView, UserView

app = FastAPI(title=settings.app_name, version="0.4.0", description="Hackathon delivery planning API and dispatcher application.")
app.include_router(operations_router)
app.include_router(planning_router)
app.include_router(rider_router)
app.include_router(customer_router)
static_dir = Path(__file__).parent / "static"
app.mount("/static", StaticFiles(directory=static_dir), name="static")


@app.middleware("http")
async def dispatcher_security_headers(request: Request, call_next):
    response = await call_next(request)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "same-origin")
    response.headers.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
    if request.url.path.startswith("/api/"):
        response.headers["Cache-Control"] = "no-store"
    if request.url.path in {"/dispatcher", "/rider", "/customer"} or request.url.path.startswith("/static/"):
        response.headers["Content-Security-Policy"] = "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; object-src 'none'; base-uri 'self'; frame-ancestors 'none'; form-action 'self'"
    return response


@app.get("/", include_in_schema=False)
def root_redirect():
    return RedirectResponse(url="/dispatcher")


@app.get("/dispatcher", include_in_schema=False)
def dispatcher_home():
    return FileResponse(static_dir / "index.html")


@app.get("/rider", include_in_schema=False)
def rider_home():
    return FileResponse(static_dir / "rider.html")


@app.get("/customer", include_in_schema=False)
def customer_home():
    return FileResponse(static_dir / "customer.html")


@app.exception_handler(IntegrityError)
def integrity_conflict(_, exc: IntegrityError):
    return JSONResponse(status_code=409, content={"detail": "Request conflicts with existing or constrained data"})


@app.get("/health", response_model=HealthView, tags=["system"])
def health(db: Session = Depends(get_db)) -> HealthView:
    try:
        db.execute(text("SELECT 1"))
    except Exception as exc:
        raise HTTPException(status_code=503, detail="Database unavailable") from exc
    return HealthView(status="ok", app=settings.app_name, timezone=settings.default_timezone,
                      locale=settings.default_locale, currency=settings.default_currency,
                      order_cutoff_local=settings.order_cutoff_local)


@app.post("/api/v1/auth/token", response_model=TokenView, tags=["identity"])
def login(payload: TokenRequest, db: Session = Depends(get_db)) -> TokenView:
    user = db.query(User).filter(User.email == payload.email.lower(), User.active.is_(True)).first()
    if user is None or not verify_password(payload.password, user.password_hash):
        raise HTTPException(status_code=401, detail="Invalid email or password")
    return TokenView(access_token=create_access_token(user), expires_in=settings.jwt_expire_minutes * 60, user=UserView.model_validate(user))


@app.get("/api/v1/me", response_model=UserView, tags=["identity"])
def me(user: User = Depends(current_user)) -> UserView:
    return UserView.model_validate(user)


@app.get("/api/v1/dispatcher/ping", tags=["identity"])
def dispatcher_ping(user: User = Depends(require_roles("dispatcher"))) -> dict[str, str]:
    return {"message": "Dispatcher access granted", "user": user.display_name}
