import uvicorn
from app.config import settings

if __name__ == "__main__":
    print(f"🚀 Starting Squad Backend API on {settings.HOST}:{settings.PORT} (Agent Engine: {settings.AGENT_ENGINE})")
    uvicorn.run("app.main:app", host=settings.HOST, port=settings.PORT, reload=True)
