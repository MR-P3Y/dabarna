import asyncio
import logging
import os
from contextlib import asynccontextmanager
from pathlib import Path
from fastapi import FastAPI, Header, Request
from fastapi.responses import JSONResponse
from redis.exceptions import BusyLoadingError, ConnectionError, TimeoutError as RedisTimeoutError
from sqlalchemy import text
from app.core.db import engine
from app.core.redis_client import close_redis, get_redis
from app.core.worker_shutdown import WorkerShutdown, wait_for_completion
from app.core import config as cfg
from app.routers.user_router import router as user_router
from app.routers.wallet_router import router as wallet_router
from app.routers.finance_router import router as finance_router
from app.routers.game_router import router as game_router
from app.routers.admin_reports_router import router as admin_reports_router
from app.routers.settings_router import router as admin_settings_router
from app.core.config import ADMIN_AUTH_ENABLED, ADMIN_AUTH_HEADER, ADMIN_TOKEN_MAP, SUPER_ADMIN_TOKEN, ADMIN_TOKENS
from app.routers.admin_events_router import router as admin_events_router
from app.routers.admin_whoami_router import router as admin_whoami_router
from app.routers.admin_rbac_router import router as admin_rbac_router
from app.routers.tg_router import router as tg_router
from app.routers.auth_router import router as auth_router
from app.routers.bot_router import router as bot_router
from app.routers.game_draw_mode_router import router as game_draw_mode_router
from app.routers.admin_users_router import router as admin_users_router
from app.routers.admin_autopilot_router import router as admin_autopilot_router
from app.routers.mini_router import router as mini_router
from app.routers.admin_audit_router import router as admin_audit_router
from app.routers.crypto_router import router as crypto_router
from app.services.crypto_deposit_service import CryptoDepositService
from app.services.crypto_worker import run_crypto_worker_forever
from app.services.game_auto_draw_worker import run_game_auto_draw_worker_forever
from app.services.game_autopilot_worker import run_game_autopilot_worker_forever

from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles

log = logging.getLogger(__name__)
REDIS_STARTUP_RETRY_SECONDS = 20.0


def _report_worker_failure(task: asyncio.Task) -> None:
    if not task.cancelled() and (exc := task.exception()) is not None:
        log.error("background worker exited: %s", task.get_name(),
                  exc_info=(type(exc), exc, exc.__traceback__))


async def _wait_for_redis(stop_event: WorkerShutdown) -> None:
    deadline = asyncio.get_running_loop().time() + REDIS_STARTUP_RETRY_SECONDS
    while not stop_event.is_set():
        try:
            ping = asyncio.create_task(asyncio.to_thread(lambda: get_redis().ping()))
            if not await wait_for_completion(ping):
                raise RuntimeError("Redis did not acknowledge the startup ping")
            return
        except (ConnectionError, RedisTimeoutError) as exc:
            if type(exc) not in (ConnectionError, RedisTimeoutError, BusyLoadingError):
                raise
            remaining = deadline - asyncio.get_running_loop().time()
            if remaining <= 0:
                raise
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=min(remaining, 0.5))
        except TimeoutError:
            pass


@asynccontextmanager
async def lifespan(app: FastAPI):
    stop_event = WorkerShutdown()
    app.state.worker_shutdown = stop_event
    tasks: list[asyncio.Task] = []
    try:
        # Redis also backs request paths, even with all periodic workers disabled.
        await _wait_for_redis(stop_event)
        if stop_event.is_set():
            yield
            return
        if cfg.CRYPTO_PAYMENTS_ENABLED:
            for warning in cfg.crypto_config_warnings():
                log.warning("crypto configuration: %s", warning)
            if cfg.CRYPTO_AUTO_CONFIRM_ENABLED and CryptoDepositService.configured_options():
                task = asyncio.create_task(
                    run_crypto_worker_forever(stop_event),
                    name="crypto-deposit-worker",
                )
                tasks.append(task)
                app.state.crypto_worker_task = task
        if cfg.GAME_AUTO_DRAW_ENABLED:
            auto_draw_task = asyncio.create_task(
                run_game_auto_draw_worker_forever(stop_event),
                name="game-auto-draw-worker",
            )
            tasks.append(auto_draw_task)
            app.state.game_auto_draw_worker_task = auto_draw_task
        if cfg.GAME_AUTOPILOT_RUNTIME_ENABLED:
            autopilot_task = asyncio.create_task(
                run_game_autopilot_worker_forever(stop_event),
                name="game-autopilot-worker",
            )
            tasks.append(autopilot_task)
            app.state.game_autopilot_worker_task = autopilot_task
        for task in tasks:
            task.add_done_callback(_report_worker_failure)
        yield
    finally:
        stop_event.request()
        try:
            if tasks:
                await wait_for_completion(asyncio.gather(*tasks, return_exceptions=True))
        finally:
            close_redis()



app = FastAPI(title="Davarna API", lifespan=lifespan)
_default_origins = [
    "http://localhost:3000",
    "http://127.0.0.1:3000",
]
app.add_middleware(
    CORSMiddleware,
    allow_origins=cfg.CORS_ALLOWED_ORIGINS or _default_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)
app.include_router(user_router)
app.include_router(wallet_router)
app.include_router(finance_router)
app.include_router(game_router)
app.include_router(admin_reports_router)
app.include_router(admin_settings_router)
app.include_router(admin_events_router)
app.include_router(admin_whoami_router)
app.include_router(admin_rbac_router)
app.include_router(tg_router)
app.include_router(auth_router)
app.include_router(bot_router)
app.include_router(game_draw_mode_router)
app.include_router(admin_users_router)
app.include_router(admin_autopilot_router)
app.include_router(mini_router)
from app.routers.tracking_router import router as tracking_router
app.include_router(tracking_router)
app.include_router(admin_audit_router)
app.include_router(crypto_router)


@app.get("/tonconnect-manifest.json", include_in_schema=False)
def tonconnect_manifest(request: Request):
    public_url = cfg.CRYPTO_PUBLIC_APP_URL or str(request.base_url).rstrip("/")
    return JSONResponse(
        {
            "url": public_url,
            "name": "Davarna",
            "iconUrl": f"{public_url}/mini/assets/bot-logo.jpg",
        },
        headers={
            "Access-Control-Allow-Origin": "*",
            "Cache-Control": "public, max-age=300",
        },
    )


mini_dir = Path(__file__).resolve().parent / "static" / "mini"
if mini_dir.exists():
    app.mount("/mini", StaticFiles(directory=str(mini_dir), html=True), name="mini")



def debug_admin_env():
    return {
        "enabled": ADMIN_AUTH_ENABLED,
        "header": ADMIN_AUTH_HEADER,
        "super_admin_token_set": bool(SUPER_ADMIN_TOKEN),
        "admin_tokens_count": len(ADMIN_TOKENS),
    }


@app.get("/health/db")
def health_db():
    with engine.connect() as conn:
        conn.execute(text("SELECT 1"))
    return {"ok": True}



@app.get("/health/settings")
def health_settings():
    with engine.connect() as conn:
        res = conn.execute(text("SELECT COUNT(*) AS c FROM app_settings")).mappings().first()
    return {"settings_rows": int(res["c"])}


from app.core.config import REDIS_URL

def debug_redis():
    return {"redis_url": REDIS_URL}

def debug_admin_whoami(x_admin_token: str | None = Header(default=None, alias="X-Admin-Token")):
    tok = (x_admin_token or "").strip()
    return {
        "got_header": bool(tok),
        "token_last4": tok[-4:] if tok else None,
        "super_token_last4": SUPER_ADMIN_TOKEN[-4:] if SUPER_ADMIN_TOKEN else None,
        "is_super": bool(SUPER_ADMIN_TOKEN) and tok == SUPER_ADMIN_TOKEN,
        "mapped_user_id": ADMIN_TOKEN_MAP.get(tok),
    }
def debug_admin_sources():
    import os
    from app.core import config
    from app.models import settings
    return {
        "os_SUPER_ADMIN_TOKENS": os.getenv("SUPER_ADMIN_TOKENS"),
        "config_SUPER_ADMIN_TOKENS": sorted(list(getattr(config, "SUPER_ADMIN_TOKENS", []))),
        "settings_SUPER_ADMIN_TOKENS": sorted(list(getattr(settings, "SUPER_ADMIN_TOKENS", []))),
        "os_ADMIN_TOKEN_MAP": os.getenv("ADMIN_TOKEN_MAP"),
        "config_ADMIN_TOKEN_MAP": getattr(config, "ADMIN_TOKEN_MAP", {}),
    }

from app.routers.public_results_router import router as public_results_router
app.include_router(public_results_router)
