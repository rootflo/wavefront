from flo_lib.http import alias_httpx

alias_httpx()
import asyncio
import glob
from contextlib import asynccontextmanager
from dotenv import load_dotenv

# ruff: noqa: E402
load_dotenv()

from authz_module import enforcement
from call_processing.log.logger import logger
from common_module.runtime_settings import RuntimeSettings
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
import uvicorn

from call_processing.di import application_container
from call_processing.middleware import add_middlewares
from call_processing.router import include_routers
from call_processing.services.common import smart_turn

config = application_container.config()
runtime = RuntimeSettings.from_config(config)
environment = runtime.app_env
# A mistyped setting stops the start-up.
enforcement.configure(config['namespaces']['enforcement'])

# Wire containers
application_container.wire(
    modules=[__name__],
    packages=[
        'call_processing.controllers',
    ],
)


# The interactive docs and the OpenAPI schema are off everywhere except dev,
# so a new/unknown APP_ENV value stays closed rather than exposing the surface.
is_dev = environment == 'dev'


@asynccontextmanager
async def lifespan(_app: FastAPI):
    # Load the end-of-turn model once, off the loop, before the first call needs it
    await asyncio.to_thread(smart_turn.warm_up)
    yield
    # Close browser (WebRTC) peer connections still open on this instance
    await application_container.webrtc_session_service().close()


app = FastAPI(
    lifespan=lifespan,
    title='Call Processing API',
    description='Real-time voice call processing with Pipecat',
    version='1.0.0',
    openapi_url='/openapi.json' if is_dev else None,
    docs_url='/docs' if is_dev else None,
    redoc_url='/redoc' if is_dev else None,
)

# Middlewares & Routers
add_middlewares(
    app,
    runtime.allowed_origins,
    runtime.app_env,
    passthrough_secret=runtime.passthrough_secret,
    platform_services=[
        service.strip()
        for service in config['namespaces']['platform_services'].split(',')
        if service.strip()
    ],
)
include_routers(app)


@app.exception_handler(Exception)
async def global_exception_handler(request: Request, exc: Exception):
    # Skip HTTPExceptions (they're handled by FastAPI)
    if isinstance(exc, HTTPException):
        raise exc

    error_message = 'An unexpected error has occurred while performing this action, please try again'
    if environment != 'production':
        error_message += f' - {str(exc)}'

    logger.error(f'Error in API call: {exc}', exc_info=True)

    return JSONResponse(
        status_code=500,
        content=error_message,
    )


# Running with Uvicorn (for local development)
if __name__ == '__main__':
    server = config['server']
    host = server['host']
    port = int(server['port'])
    print(f'Starting application in environment: {environment}')
    if environment == 'production':
        uvicorn.run(
            'server:app',
            host=host,
            port=port,
            workers=1,
            log_level=server['uvicorn_log_level'],
        )
        print(f'Started application in environment: {environment}')

    else:
        dirs = glob.glob('../../..//**/*_module/**', recursive=True)
        dirs.extend(glob.glob('../../..//**/plugins/**', recursive=True))
        dirs.extend(glob.glob('../../..//**/packages/**', recursive=True))
        dirs.append('../../call_processing')

        uvicorn.run(
            'server:app',
            host=host,
            port=port,
            workers=1,
            reload=True,
            reload_includes=dirs,
            log_level=server['reload_log_level'],
        )
        print(f'Started application in environment: {environment}')
