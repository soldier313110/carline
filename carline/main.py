import asyncio
from contextlib import asynccontextmanager, suppress
import logging
import secrets
from typing import Annotated

from fastapi import Depends, FastAPI, Header, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from fastapi.staticfiles import StaticFiles
from pydantic import Field
from starlette.concurrency import run_in_threadpool

from .config import Config, ROOT, TEHRAN
from .domain import ContactIn, ContactPatch, Strict
from .engines import GapEngine, MockEngine
from .prompts import active_prompt
from .store import Problem, Store, now_utc
from .survey import Survey, Utterance
from .voice import MAX_AUDIO_BYTES, Voice

logger = logging.getLogger(__name__)
STATIC = ROOT / 'static'
basic = HTTPBasic(auto_error=False)
Revision = Annotated[int, Header(alias='X-Call-Revision', ge=0, le=30)]


class TextTurn(Strict):
    text: str = Field(min_length=1, max_length=900)


DEMO = (
    ('+12025550101', 'ترجیح روشن', 'en'), ('+12025550102', 'گفتار نویزی', 'en'),
    ('+12025550103', 'ترجیح مبهم', 'en'), ('+12025550104', 'درخواست خارج از دامنه', 'en'),
    ('+12025550105', 'تماس آزاد فارسی', 'fa'),
)


def scheduler_due(now, schedule):
    return now.astimezone(TEHRAN).strftime('%H:%M') >= schedule


async def scheduler(service, schedule):
    while True:
        try:
            now = service.clock()
            if scheduler_due(now, schedule):
                result = await run_in_threadpool(service.job)
                if not result['already_run']:
                    logger.info('Daily job: %s', result['job'])
            else:
                await run_in_threadpool(service.store.maintain, now)
        except Exception:
            logger.exception('Daily scheduler error; will retry')
        await asyncio.sleep(30)


def create_app(config: Config | None = None):
    @asynccontextmanager
    async def lifespan(app):
        cfg = config if config is not None else Config.load()
        active_prompt()
        store = Store(cfg.database)
        store.initialize()
        engine = GapEngine(cfg) if cfg.engine == 'gap' else MockEngine()
        service = Survey(store, engine, cfg.engine, cfg.model if cfg.engine == 'gap' else 'local-rules')
        app.state.config, app.state.service, app.state.voice = cfg, service, Voice(cfg)
        task = asyncio.create_task(scheduler(service, cfg.schedule)) if cfg.schedule_enabled else None
        try:
            yield
        finally:
            if task:
                task.cancel()
                with suppress(asyncio.CancelledError):
                    await task
            engine.close()

    app = FastAPI(lifespan=lifespan, title='Carline', docs_url=None, redoc_url=None, openapi_url=None)

    @app.middleware('http')
    async def headers(request, call_next):
        response = await call_next(request)
        response.headers['X-Content-Type-Options'] = 'nosniff'
        response.headers['Referrer-Policy'] = 'no-referrer'
        response.headers['X-Frame-Options'] = 'DENY'
        response.headers['Content-Security-Policy'] = "default-src 'self'; media-src 'self' blob:; style-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'"
        if not request.url.path.startswith('/static/'):
            response.headers['Cache-Control'] = 'no-store'
        return response

    @app.exception_handler(Problem)
    async def problem(request, exc):
        return JSONResponse({'code': exc.code, 'message': exc.detail}, status_code=exc.status,
                            headers={'WWW-Authenticate': 'Basic realm="Carline", charset="UTF-8"'} if exc.status == 401 else None)

    def admin(request: Request, credentials: Annotated[HTTPBasicCredentials | None, Depends(basic)]):
        cfg = request.app.state.config
        if not cfg.allow_no_auth:
            if not credentials or not secrets.compare_digest(credentials.username.encode(), b'admin') or not secrets.compare_digest(credentials.password.encode(), cfg.password.encode()):
                raise Problem(401, 'login_required', 'ورود مدیر لازم است.')
        if request.method not in {'GET', 'HEAD'} and request.headers.get('X-Carline-Request') != '1':
            raise Problem(403, 'missing_origin_header', 'درخواست تغییر وضعیت باید از داشبورد یا CLI مجاز بیاید.')
        return request.app.state.service

    Auth = Annotated[Survey, Depends(admin)]
    app.mount('/static', StaticFiles(directory=STATIC), name='static')

    @app.get('/healthz')
    def health():
        return {'status': 'ok'}

    @app.get('/')
    def dashboard(service: Auth):
        return FileResponse(STATIC / 'index.html')

    @app.get('/api/state')
    def state(request: Request, service: Auth):
        cfg, prompt = request.app.state.config, active_prompt()
        return {**service.store.overview(service.clock()), 'config': {
            'engine': service.mode, 'model': service.model, 'prompt': prompt.version, 'digest': prompt.digest,
            'time': cfg.schedule, 'enabled': cfg.schedule_enabled, 'voice': request.app.state.voice.status()}}

    @app.post('/api/contacts', status_code=201)
    def add_contact(body: ContactIn, service: Auth):
        return dict(service.store.add_contact(body, service.clock()))

    @app.patch('/api/contacts/{contact_id}')
    def patch_contact(contact_id: int, body: ContactPatch, service: Auth):
        return service.store.update_contact(contact_id, body.status, service.clock())

    @app.post('/api/demo')
    def demo(service: Auth):
        count = 0
        for phone, label, language in DEMO:
            try:
                service.store.add_contact(ContactIn(phone=phone, label=label, language=language), service.clock())
                count += 1
            except Problem as exc:
                if exc.code != 'duplicate_contact':
                    raise
        return {'added': count}

    @app.post('/api/jobs/run')
    def run_job(service: Auth):
        return service.job('manual-job')

    @app.post('/api/calls', status_code=201)
    def start_call(body: ContactIn, service: Auth):
        return service.start(body.phone)

    @app.get('/api/calls/{key}')
    def detail(key: str, service: Auth):
        return service.store.detail(key)

    @app.post('/api/calls/{key}/text')
    def text_turn(key: str, body: TextTurn, revision: Revision, service: Auth):
        return service.turn(key, revision, Utterance(body.text, channel='text'))

    @app.post('/api/calls/{key}/audio')
    async def audio_turn(key: str, request: Request, revision: Revision, service: Auth):
        call, _ = await run_in_threadpool(service._snapshot, key, revision)
        data = bytearray()
        async for chunk in request.stream():
            if len(data) + len(chunk) > MAX_AUDIO_BYTES:
                raise Problem(413, 'audio_too_large', 'حجم نوبت صوتی بیش از حد مجاز است.')
            data.extend(chunk)
        utterance = await run_in_threadpool(request.app.state.voice.transcribe, bytes(data), call['language'])
        return await run_in_threadpool(service.turn, key, revision, utterance)

    @app.post('/api/calls/{key}/end')
    def end_call(key: str, revision: Revision, service: Auth):
        return service.hangup(key, revision)

    @app.get('/api/calls/{key}/reply/{seq}.wav')
    def reply(key: str, seq: int, request: Request, service: Auth):
        call = service.store.detail(key)
        turn = next((t for t in call['transcript'] if t['seq'] == seq and t['role'] == 'agent'), None)
        if not turn:
            raise Problem(404, 'no_reply', 'پاسخ صوتی پیدا نشد.')
        return Response(request.app.state.voice.synthesize(turn['text'], call['language']), media_type='audio/wav')

    return app


app = create_app()
