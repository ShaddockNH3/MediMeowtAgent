from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
REPO_ROOT = BASE_DIR.parent
load_dotenv(BASE_DIR / ".env")

SECRET_KEY = os.getenv("SECRET_KEY", "dev-medmind-secret-change-in-prod")
DATABASE_URL = os.getenv("DATABASE_URL", f"sqlite:///{(BASE_DIR / 'runtime' / 'medmind.db').as_posix()}")
AI_GRPC_TARGET = os.getenv("AI_GRPC_TARGET", "127.0.0.1:50051")
UPLOAD_DIR = BASE_DIR / "runtime" / "uploads"
SKILLS_DIR = REPO_ROOT / "ai-service" / "app" / "skills"
CORS_ORIGINS = [o.strip() for o in os.getenv("CORS_ORIGINS", "http://localhost:5173,http://127.0.0.1:5173").split(",") if o.strip()]
MAX_UPLOAD_BYTES = 10 * 1024 * 1024
