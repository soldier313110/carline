import hashlib
from dataclasses import dataclass
from functools import lru_cache
import json
import re

from .config import ROOT


@dataclass(frozen=True)
class Prompt:
    version: str
    digest: str
    dialogue: str
    extraction: str


@lru_cache(maxsize=16)
def load_prompt(version: str) -> Prompt:
    if not re.fullmatch(r'v\d+\.\d+\.\d+', version):
        raise ValueError('Invalid prompt version')
    folder = ROOT / 'prompts' / version
    dialogue = (folder / 'dialogue.txt').read_text(encoding='utf-8')
    extraction = (folder / 'extract.txt').read_text(encoding='utf-8')
    digest = hashlib.sha256((dialogue + '\x00' + extraction).encode()).hexdigest()
    manifest = json.loads((ROOT / 'prompts/manifest.json').read_text())
    if manifest.get(version) != digest:
        raise ValueError(f'Prompt {version} does not match its version manifest. Create a new version.')
    return Prompt(version, digest, dialogue, extraction)


def active_prompt():
    return load_prompt((ROOT / 'prompts/active.txt').read_text().strip())
