from fastapi import FastAPI

from sandbox.mock_carriers.reference import reference_router


def create_app(token: str = "reference-test-token") -> FastAPI:
    app = FastAPI(openapi_url=None, docs_url=None, redoc_url=None)
    app.include_router(reference_router(token))
    return app
