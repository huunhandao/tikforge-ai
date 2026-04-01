from fastapi import FastAPI
from fastapi.responses import RedirectResponse

from app.api.routes import auth_router, router
from app.core.config import settings

app = FastAPI(title=settings.app_name)
app.include_router(router)
app.include_router(auth_router)


@app.get("/", include_in_schema=False)
def root() -> RedirectResponse:
    return RedirectResponse(url="/api/dashboard/view")
