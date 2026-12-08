import os
import uvicorn
import logging
from contextlib import asynccontextmanager
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from app.api.routers import api_router
from app.database.connection import create_stock_price_table, close_db_connection
from app.config.settings import CORS_ORIGINS, LOG_LEVEL

# Log level is configurable via the LOG_LEVEL env var (default INFO).
logging.basicConfig(level=getattr(logging, LOG_LEVEL, logging.INFO))


@asynccontextmanager
async def lifespan(_: FastAPI):
    await create_stock_price_table()
    try:
        yield
    finally:
        await close_db_connection()


app = FastAPI(
    title="MSignalAI Backend",
    description="API for MSignalAI to fetch stock data.",
    version="0.1.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=CORS_ORIGINS,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(api_router)

@app.get("/")
def read_root():
    """
    Root endpoint to welcome users to the API.
    """
    return {"message": "Welcome to the MSignalAI API"}

@app.get("/health")
def health_check():
    """
    Health check endpoint.
    """
    # K_REVISION is set by Cloud Run, which makes it easy to see which revision is serving traffic.
    return {"status": "ok", "revision": os.getenv("K_REVISION")}

if __name__ == "__main__":
    uvicorn.run(app, host="0.0.0.0", port=8000)