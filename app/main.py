from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from app.handler import handle_request

app = FastAPI()


@app.exception_handler(Exception)
async def catch_all_exception_handler(request: Request, exc: Exception) -> JSONResponse:
    return JSONResponse(status_code=500, content={"error": "INTERNAL_ERROR"})


@app.get("/health")
async def health() -> JSONResponse:
    return JSONResponse(status_code=200, content={"status": "ok"})


@app.post("/decide")
async def decide(request: Request) -> JSONResponse:
    raw = await request.body()
    status_code, body = await handle_request(raw)
    return JSONResponse(status_code=status_code, content=body)
