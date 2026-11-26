from contextlib import asynccontextmanager
from urllib.parse import quote, urlsplit

from fastapi import Depends, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy.exc import DataError, DBAPIError, IntegrityError
from starlette.exceptions import HTTPException as StarletteHTTPException

from . import pages
from .config import COOKIE_SECURE, ENABLE_DOCS, MAX_BODY_BYTES, SEED_DEMO_DATA
from .db import SessionLocal
from .deps import get_current_user
from .routes import admin, appointments, doctors, people
from .seed import seed


@asynccontextmanager
async def lifespan(_):
    if SEED_DEMO_DATA:
        with SessionLocal() as session:
            seed(session)
            session.commit()
    yield


# get_current_user runs for every route, so every page can show who is logged in
app = FastAPI(title="ClinicFlow", version="1.0", lifespan=lifespan, dependencies=[Depends(get_current_user)],
              docs_url="/docs" if ENABLE_DOCS else None, redoc_url=None, openapi_url="/openapi.json" if ENABLE_DOCS else None)

# Scripts and styles are inline in the templates, so they need 'unsafe-inline'; everything else is limited to this site,
# and a page cannot be framed or send a form elsewhere.
CSP = ("default-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'; script-src 'self' 'unsafe-inline'; "
       "object-src 'none'; base-uri 'self'; form-action 'self'; frame-ancestors 'none'")
CHANGES = {"POST", "PUT", "PATCH", "DELETE"}


@app.middleware("http")
async def protect(request: Request, call_next):
    """Checks every request gets, and the headers every answer gets."""
    refused = None
    if request.method in CHANGES:
        origin, length = request.headers.get("origin"), request.headers.get("content-length", "0")
        if origin is not None and urlsplit(origin).netloc != request.headers.get("host"):
            refused = JSONResponse({"detail": "Cross-site request refused"}, status_code=403)  # a browser always sends Origin from another site
        elif not length.isdigit() or int(length) > MAX_BODY_BYTES:
            refused = JSONResponse({"detail": "Request too large"}, status_code=413)
    response = refused or await call_next(request)
    path, headers = request.url.path, response.headers
    headers["X-Content-Type-Options"] = "nosniff"
    headers["X-Frame-Options"] = "DENY"
    headers["Referrer-Policy"] = "same-origin"
    headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
    if not path.startswith(("/docs", "/openapi.json")):  # the API documentation loads its viewer from a CDN
        headers["Content-Security-Policy"] = CSP
    if not path.startswith("/static"):
        headers["Cache-Control"] = "no-store"  # medical data must not be kept by the browser or a proxy, nor shown by Back after logout
    if COOKIE_SECURE:
        headers["Strict-Transport-Security"] = "max-age=31536000"
    return response
for module in (doctors, appointments, people, admin):
    app.include_router(module.router)
app.include_router(pages.router)
app.mount("/static", StaticFiles(directory="static"), name="static")


def render_error(request: Request, status_code: int, message: str):
    titles = {403: "You are not allowed to open this page", 404: "Page not found", 422: "Invalid request"}
    messages = {403: "Your account does not have access to this page.", 404: "The page you are looking for does not exist."}
    return pages.render(request, "error.html", status_code=status_code, code=status_code,
                        title=titles.get(status_code, "Something went wrong"), message=messages.get(status_code, message))


@app.exception_handler(StarletteHTTPException)
def http_error(request: Request, exc: StarletteHTTPException):
    if request.url.path.startswith("/api"):  # the API wants JSON
        return JSONResponse({"detail": exc.detail}, status_code=exc.status_code)
    if exc.status_code == 401:  # a page and nobody logged in: send the person to the login form
        return RedirectResponse("/login?next=" + quote(request.url.path), status_code=303)
    return render_error(request, exc.status_code, str(exc.detail))


@app.exception_handler(RequestValidationError)
def validation_error(request: Request, exc: RequestValidationError):
    """One short message per invalid field."""
    errors = [{"field": ".".join(str(p) for p in e["loc"][1:]), "message": e["msg"]} for e in exc.errors()]
    message = "; ".join(f"{e['field']}: {e['message'].removeprefix('Value error, ')}" for e in errors)
    if request.url.path.startswith("/api"):
        return JSONResponse({"detail": message, "errors": errors}, status_code=422)
    return render_error(request, 422, message)


def database_error(status: int, message: str):
    """A database rule the code did not expect to fire: report it, never a stack trace."""
    def handler(request: Request, exc: DBAPIError):
        if request.url.path.startswith("/api"):
            return JSONResponse({"detail": message}, status_code=status)
        return render_error(request, status, message)
    return handler


app.add_exception_handler(DataError, database_error(422, "Some of the submitted values are not valid"))
app.add_exception_handler(IntegrityError, database_error(409, "The request conflicts with existing data"))
