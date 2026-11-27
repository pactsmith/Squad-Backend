import sys
from pathlib import Path

# Ensure Squad-Backend root and Agent_WorkFlow are importable when executed from any directory
_BASE_DIR = Path(__file__).resolve().parent
if str(_BASE_DIR) not in sys.path:
    sys.path.insert(0, str(_BASE_DIR))
_WORKFLOW_DIR = _BASE_DIR / "Agent_WorkFlow"
if str(_WORKFLOW_DIR) not in sys.path:
    sys.path.insert(0, str(_WORKFLOW_DIR))

import uvicorn
from app.config import settings

if __name__ == "__main__":
    print(f"🚀 Starting Squad Backend API on {settings.HOST}:{settings.PORT} (Agent Engine: {settings.AGENT_ENGINE})")
    uvicorn.run("app.main:app", host=settings.HOST, port=settings.PORT, reload=True)
