from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from app.config import settings
from app.api.v1 import api_v1_router

app = FastAPI(
    title="Squad Backend API · Synapse Orchestration",
    version="1.0.0",
    description="3-Tier Enterprise Backend for Squad: Auth, Squads, Realtime Messages, and Pluggable LangGraph AI Agents.",
    docs_url="/docs",
    redoc_url="/redoc"
)

# CORS Middleware configuration
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.CORS_ORIGINS if settings.CORS_ORIGINS else ["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Include v1 API endpoints
app.include_router(api_v1_router)

@app.get("/health", tags=["Health & Status"])
@app.get("/api/v1/health", tags=["Health & Status"])
async def health_check():
    return {
        "status": "healthy",
        "version": "1.0.0",
        "agent_engine": settings.AGENT_ENGINE,
        "supabase_connected": bool(settings.SUPABASE_URL and settings.is_service_role_configured),
        "orchestrator_status": "online",
        "supported_agents": ["tech-lead", "qa-agent", "product-mgr"],
    }

@app.get("/", tags=["Health & Status"])
async def root():
    return {
        "name": "Squad Backend API",
        "version": "1.0.0",
        "docs": "/docs",
        "api_v1": "/api/v1"
    }
