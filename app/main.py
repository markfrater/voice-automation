from pathlib import Path
from fastapi import FastAPI
from fastapi.templating import Jinja2Templates
from app.config import settings
from app.database.database import init_db
from app.dashboard.routes import router
from app.pipeline.leads import router as leads_router
from app.pipeline.control import router as control_router
from app.outreach.routes import router as outreach_router
from app.outreach.monitor import router as monitor_router
from app.inbound.routes import router as inbound_router
from app.importer.routes import router as import_router

app = FastAPI(title=settings.app_name)
templates = Jinja2Templates(directory=str(Path(__file__).parent / "dashboard" / "templates"))
app.state.templates = templates

@app.on_event("startup")
def startup():
    init_db()

app.include_router(router)
app.include_router(leads_router)
app.include_router(control_router)
app.include_router(outreach_router)
app.include_router(monitor_router)
app.include_router(inbound_router)
app.include_router(import_router)