"""Servidor FastAPI y gestor de eventos en tiempo real (SSE) para Falabella Scraper Pro."""

from __future__ import annotations

import asyncio
import json
import subprocess
from collections import deque
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path
from typing import Any, Literal, Optional
from urllib.parse import quote

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel, Field

from scraper_engine import (
    FalabellaScraperEngine,
    ScrapeConfig,
    validate_falabella_url,
)

APP_DIR = Path(__file__).resolve().parent
STATIC_DIR = APP_DIR / "static"
EXPORTS_DIR = APP_DIR / "exports"
PROFILE_DIR = APP_DIR / "browser_profile"


class StartScrapeRequest(BaseModel):
    """Cuerpo de solicitud para iniciar una nueva extracción."""

    url: str = Field(..., description="URL filtrada de falabella.com.pe")
    delay_min_ms: int = Field(1800, ge=300, le=60000)
    delay_max_ms: int = Field(3400, ge=300, le=60000)
    max_pages: int = Field(0, ge=0, le=10000)
    visible_browser: bool = False


class ScraperHub:
    """Coordina el motor de extracción, el historial de logs y los clientes SSE."""

    def __init__(self) -> None:
        self.engine = FalabellaScraperEngine(
            profile_dir=PROFILE_DIR,
            exports_dir=EXPORTS_DIR,
            on_event=self._handle_engine_event,
        )
        self.subscribers: set[asyncio.Queue[str]] = set()
        self.logs: deque[dict[str, str]] = deque(maxlen=200)
        self.task: Optional[asyncio.Task[Any]] = None
        self.current_config: dict[str, Any] = {
            "url": "",
            "delay_min_ms": 1800,
            "delay_max_ms": 3400,
            "max_pages": 0,
            "visible_browser": False,
        }

    def is_active(self) -> bool:
        return self.task is not None and not self.task.done()

    def _build_exports_info(self) -> dict[str, Any]:
        raw_name = self.engine.last_raw_csv
        clean_name = self.engine.last_clean_csv
        return {
            "raw_csv_filename": raw_name,
            "clean_csv_filename": clean_name,
            "raw_csv_url": (
                f"/api/export/raw?file={quote(raw_name)}" if raw_name else None
            ),
            "clean_csv_url": (
                f"/api/export/clean?file={quote(clean_name)}" if clean_name else None
            ),
            "exports_dir": str(EXPORTS_DIR),
        }

    def _enrich_metrics(self, metrics: dict[str, Any]) -> dict[str, Any]:
        enriched = dict(metrics)
        enriched["exports"] = self._build_exports_info()
        enriched["config"] = dict(self.current_config)
        return enriched

    def get_snapshot(self) -> dict[str, Any]:
        snapshot = self._enrich_metrics(self.engine.get_metrics_snapshot())
        if self.engine.clean_products:
            snapshot["preview"] = self.engine.clean_products[:50]
        else:
            all_products = list(self.engine.products_map.values())
            snapshot["preview"] = all_products[-50:][::-1]
        snapshot["logs"] = list(self.logs)[-100:]
        return snapshot

    def format_sse(self, event_type: str, data: Any) -> str:
        serialized = json.dumps(data, ensure_ascii=False)
        return f"event: {event_type}\ndata: {serialized}\n\n"

    def broadcast(self, event_type: str, data: Any) -> None:
        message = self.format_sse(event_type, data)
        for queue in list(self.subscribers):
            if queue.full():
                try:
                    queue.get_nowait()
                except asyncio.QueueEmpty:
                    pass
            try:
                queue.put_nowait(message)
            except asyncio.QueueFull:
                pass

    def append_log(self, level: str, message: str) -> dict[str, str]:
        entry = {
            "ts": datetime.now().strftime("%H:%M:%S"),
            "level": level,
            "message": message,
        }
        self.logs.append(entry)
        return entry

    async def _handle_engine_event(self, payload: dict[str, Any]) -> None:
        event_type = str(payload.get("type") or "state")
        if event_type == "log":
            entry = self.append_log(
                str(payload.get("level") or "info"),
                str(payload.get("message") or ""),
            )
            self.broadcast("log", entry)
        elif event_type in ("state", "done"):
            raw_snap = payload.get("snapshot") or self.engine.get_metrics_snapshot()
            self.broadcast(event_type, self._enrich_metrics(raw_snap))
        elif event_type == "products":
            self.broadcast(
                "products",
                {
                    "items": payload.get("items") or [],
                    "total": len(self.engine.products_map),
                },
            )

    async def start(self, req: StartScrapeRequest) -> None:
        validated_url = validate_falabella_url(req.url)
        if req.delay_min_ms > req.delay_max_ms:
            raise ValueError(
                "El delay mínimo no puede ser mayor que el delay máximo."
            )

        config = ScrapeConfig(
            url=validated_url,
            delay_min_ms=req.delay_min_ms,
            delay_max_ms=req.delay_max_ms,
            max_pages=req.max_pages,
            visible_browser=req.visible_browser,
        )
        self.current_config = {
            "url": config.url,
            "delay_min_ms": config.delay_min_ms,
            "delay_max_ms": config.delay_max_ms,
            "max_pages": config.max_pages,
            "visible_browser": config.visible_browser,
        }
        self.logs.clear()
        entry = self.append_log("info", "Nueva sesión de extracción iniciada.")
        self.broadcast("log", entry)
        self.task = asyncio.create_task(self.engine.run(config))

    def subscribe(self) -> asyncio.Queue[str]:
        queue: asyncio.Queue[str] = asyncio.Queue(maxsize=256)
        self.subscribers.add(queue)
        return queue

    def unsubscribe(self, queue: asyncio.Queue[str]) -> None:
        self.subscribers.discard(queue)


hub = ScraperHub()


@asynccontextmanager
async def lifespan(_: FastAPI):
    EXPORTS_DIR.mkdir(parents=True, exist_ok=True)
    PROFILE_DIR.mkdir(parents=True, exist_ok=True)
    yield
    if hub.is_active() and hub.task is not None:
        hub.engine.request_stop()
        try:
            await asyncio.wait_for(asyncio.shield(hub.task), timeout=3.0)
        except (asyncio.TimeoutError, asyncio.CancelledError, Exception):
            if not hub.task.done():
                hub.task.cancel()
                try:
                    await hub.task
                except (asyncio.CancelledError, Exception):
                    pass


app = FastAPI(title="Falabella Scraper Pro", lifespan=lifespan)


@app.get("/", include_in_schema=False)
async def serve_index() -> FileResponse:
    index_path = STATIC_DIR / "index.html"
    if not index_path.is_file():
        raise HTTPException(status_code=404, detail="No se encontró static/index.html")
    return FileResponse(index_path, headers={"Cache-Control": "no-cache"})


@app.get("/icon.svg", include_in_schema=False)
async def serve_icon() -> FileResponse:
    icon_path = APP_DIR / "icon.svg"
    if not icon_path.is_file():
        raise HTTPException(status_code=404, detail="No se encontró icon.svg")
    return FileResponse(icon_path, media_type="image/svg+xml")


@app.get("/api/health")
async def health() -> dict[str, str]:
    return {"status": "ok", "app": "falabella-scraper-pro"}


@app.get("/api/state")
async def get_state() -> dict[str, Any]:
    return hub.get_snapshot()


@app.post("/api/start")
async def start_scrape(req: StartScrapeRequest) -> dict[str, Any]:
    if hub.is_active():
        raise HTTPException(
            status_code=409,
            detail="Ya hay una extracción en curso. Páusala o deténla antes de iniciar otra.",
        )

    try:
        await hub.start(req)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    return {"ok": True, "status": hub.engine.status}


@app.post("/api/pause")
async def toggle_pause() -> dict[str, Any]:
    if not hub.is_active() or hub.engine.status not in ("running", "paused"):
        raise HTTPException(
            status_code=409,
            detail="No hay ninguna extracción activa para pausar o reanudar.",
        )

    new_status = hub.engine.toggle_pause()
    msg = (
        "Pausa solicitada por el usuario."
        if new_status == "paused"
        else "Reanudación solicitada por el usuario."
    )
    entry = hub.append_log("warn" if new_status == "paused" else "info", msg)
    hub.broadcast("log", entry)
    hub.broadcast("state", hub._enrich_metrics(hub.engine.get_metrics_snapshot()))
    return {"ok": True, "status": new_status}


@app.post("/api/stop")
async def stop_scrape() -> dict[str, Any]:
    if not hub.is_active():
        raise HTTPException(
            status_code=409,
            detail="No hay ninguna extracción activa para detener.",
        )

    hub.engine.request_stop()
    entry = hub.append_log(
        "warn",
        "Detención solicitada. Cerrando navegador y guardando productos recolectados...",
    )
    hub.broadcast("log", entry)
    hub.broadcast("state", hub._enrich_metrics(hub.engine.get_metrics_snapshot()))
    return {"ok": True, "status": hub.engine.status, "stopping": True}


@app.get("/api/stream")
async def stream_events() -> StreamingResponse:
    queue = hub.subscribe()

    async def event_generator():
        try:
            yield hub.format_sse("snapshot", hub.get_snapshot())
            while True:
                try:
                    msg = await asyncio.wait_for(queue.get(), timeout=15.0)
                    yield msg
                except asyncio.TimeoutError:
                    yield ": keepalive\n\n"
        except asyncio.CancelledError:
            pass
        finally:
            hub.unsubscribe(queue)

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@app.get("/api/products")
async def list_products(
    q: str = Query("", description="Filtro de búsqueda sobre los productos recolectados"),
    limit: int = Query(50, ge=1, le=200),
    dataset: Literal["auto", "clean", "raw"] = Query(
        "auto", description="Dataset a consultar: auto, clean o raw"
    ),
) -> dict[str, Any]:
    if dataset == "clean":
        source_products = list(hub.engine.clean_products)
    elif dataset == "raw":
        source_products = list(hub.engine.raw_products)[::-1]
    else:
        if hub.engine.clean_products:
            source_products = list(hub.engine.clean_products)
        else:
            source_products = list(hub.engine.products_map.values())[::-1]

    total_all = len(source_products)
    term = q.strip().lower()

    if term:
        search_fields = (
            "Nombre",
            "Marca",
            "SKU",
            "ID Producto",
            "Vendedor",
            "Patrocinado",
            "Vendido por Falabella",
        )
        matched = [
            item
            for item in source_products
            if any(term in str(item.get(field) or "").lower() for field in search_fields)
        ]
    else:
        matched = source_products

    return {
        "total": total_all,
        "matched": len(matched),
        "items": matched[:limit],
    }


@app.get("/api/export/{dataset}")
async def download_export(
    dataset: Literal["raw", "clean"],
    file: Optional[str] = Query(None, description="Nombre opcional del archivo CSV en exports/"),
) -> FileResponse:
    target_name = file or (
        hub.engine.last_raw_csv if dataset == "raw" else hub.engine.last_clean_csv
    )
    if not target_name:
        raise HTTPException(
            status_code=404,
            detail=f"Aún no se ha generado el archivo CSV '{dataset}' en esta sesión.",
        )

    exports_root = EXPORTS_DIR.resolve()
    candidate = (exports_root / target_name).resolve()
    if not candidate.is_relative_to(exports_root) or candidate.parent != exports_root:
        raise HTTPException(status_code=400, detail="Ruta de exportación inválida.")

    if candidate.suffix.lower() != ".csv":
        raise HTTPException(
            status_code=400, detail="Solo se permite descargar archivos con extensión .csv."
        )

    if not candidate.is_file():
        raise HTTPException(
            status_code=404, detail="El archivo CSV solicitado no existe en disco."
        )

    return FileResponse(
        path=candidate,
        media_type="text/csv; charset=utf-8",
        filename=candidate.name,
    )


@app.post("/api/open-exports")
async def open_exports_folder() -> dict[str, Any]:
    EXPORTS_DIR.mkdir(parents=True, exist_ok=True)
    try:
        subprocess.Popen(
            ["xdg-open", str(EXPORTS_DIR)],
            start_new_session=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    except FileNotFoundError as exc:
        raise HTTPException(
            status_code=500,
            detail="No se encontró xdg-open para abrir el explorador de archivos.",
        ) from exc

    return {"ok": True, "path": str(EXPORTS_DIR)}
