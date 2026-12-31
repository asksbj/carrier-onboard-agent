from fastapi import FastAPI

from sandbox.mock_carriers.mock_drift import drift_router
from sandbox.mock_carriers.mock_pseudo_200 import pseudo_200_router
from sandbox.mock_carriers.reference import reference_router


def create_app(token: str = "reference-test-token") -> FastAPI:
    app = FastAPI(openapi_url=None, docs_url=None, redoc_url=None)
    app.include_router(reference_router(token))
    app.include_router(drift_router())
    app.include_router(pseudo_200_router())
    return app
