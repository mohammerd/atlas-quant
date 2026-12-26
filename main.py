"""Repository-root Vercel FastAPI entrypoint.

The backend service uses the repository root so the installed atlas-quant
distribution can import the shared src/atlas_quant package.
"""
from atlas_quant.api.main import app

__all__ = ["app"]
