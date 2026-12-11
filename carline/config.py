from dataclasses import dataclass
from pathlib import Path
import os
import re
from zoneinfo import ZoneInfo

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[1]
TEHRAN = ZoneInfo('Asia/Tehran')


def flag(name: str, default='0') -> bool:
    return os.getenv(name, default) == '1'


@dataclass(frozen=True)
class Config:
    database: Path
    assets: Path
    engine: str = 'mock'
    api_key: str = ''
    base_url: str = 'https://api.gapgpt.app/v1'
    model: str = 'gemini-2.5-flash-lite'
    schedule: str = '10:00'
    schedule_enabled: bool = True
    password: str = ''
    allow_no_auth: bool = False
    threads: int = 2

    @classmethod
    def load(cls):
        load_dotenv(ROOT / '.env')
        password = os.getenv('CARLINE_ADMIN_PASSWORD', '')
        cfg = cls(
            Path(os.getenv('CARLINE_DB', ROOT / 'data/carline.sqlite3')),
            Path(os.getenv('CARLINE_ASSETS', ROOT / 'voice-assets')),
            os.getenv('CARLINE_ENGINE', 'gap'),
            os.getenv('GAPGPT_API_KEY', '').strip(),
            os.getenv('GAPGPT_BASE_URL', 'https://api.gapgpt.app/v1').rstrip('/'),
            os.getenv('GAPGPT_MODEL', 'gemini-2.5-flash-lite'),
            os.getenv('CARLINE_DAILY_AT', '10:00'), flag('CARLINE_SCHEDULE', '1'),
            password, flag('CARLINE_ALLOW_UNAUTHENTICATED'),
            int(os.getenv('CARLINE_CPU_THREADS', '2')),
        )
        if cfg.engine not in {'gap', 'mock'} or (cfg.engine == 'gap' and not cfg.api_key):
            raise ValueError('Set GAPGPT_API_KEY for CARLINE_ENGINE=gap, or explicitly choose mock.')
        if not cfg.base_url.startswith('https://'):
            raise ValueError('GAPGPT_BASE_URL must use HTTPS.')
        if not re.fullmatch(r'(?:[01][0-9]|2[0-3]):[0-5][0-9]', cfg.schedule):
            raise ValueError('CARLINE_DAILY_AT must use HH:MM (Asia/Tehran).')
        if cfg.threads < 1 or cfg.threads > 16:
            raise ValueError('CARLINE_CPU_THREADS must be between 1 and 16.')
        if not cfg.allow_no_auth and len(password) < 16:
            raise ValueError('Set CARLINE_ADMIN_PASSWORD (at least 16 characters), or allow unauthenticated local development explicitly.')
        return cfg
