"""Fetch offline speech assets before starting the server (no download on request)."""
import os
from pathlib import Path
import subprocess

ROOT = Path(os.environ.get('CARLINE_ASSETS', 'voice-assets'))
HF = os.environ.get('CARLINE_HF_ENDPOINT', 'https://huggingface.co').rstrip('/')
WHISPER_REV = 'main'
PIPER_REV = 'main'
VOICES = {'fa': 'fa/fa_IR/ganji/medium/fa_IR-ganji-medium', 'en': 'en/en_US/lessac/medium/en_US-lessac-medium'}


def fetch(url: str, dest: Path):
    if dest.is_file() and dest.stat().st_size > 0:
        return
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_suffix(dest.suffix + '.part')
    subprocess.run(['curl', '-fLsS', '--retry', '3', '--max-time', '360', '-o', str(part), f'{url}?download=true'], check=True)
    part.replace(dest)
    print(dest, flush=True)


if __name__ == '__main__':
    for file in ('config.json', 'tokenizer.json', 'vocabulary.txt', 'model.bin'):
        fetch(f'{HF}/Systran/faster-whisper-base/resolve/{WHISPER_REV}/{file}', ROOT / 'whisper' / file)
    for language, path in VOICES.items():
        for ext in ('.onnx', '.onnx.json'):
            fetch(f'{HF}/rhasspy/piper-voices/resolve/{PIPER_REV}/{path}{ext}', ROOT / f'{language}{ext}')
        fetch(f'{HF}/rhasspy/piper-voices/resolve/{PIPER_REV}/{path.rsplit("/", 1)[0]}/MODEL_CARD', ROOT / f'{language}-MODEL_CARD')
