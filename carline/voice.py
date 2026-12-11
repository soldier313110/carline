from collections import OrderedDict
from io import BytesIO
import re
import subprocess
from threading import Lock
import wave

from .store import Problem
from .survey import Utterance

MAX_AUDIO_BYTES = 3 * 1024 * 1024
MAX_SECONDS = 24


class Voice:
    def __init__(self, config):
        self.assets, self.threads = config.assets, config.threads
        self.lock = Lock()
        self.asr = None
        self.voices = {}
        self.cache = OrderedDict()

    def status(self):
        missing = [p for p in ('whisper/model.bin', 'whisper/config.json', 'whisper/tokenizer.json',
                               'whisper/vocabulary.txt', 'en.onnx', 'en.onnx.json', 'fa.onnx', 'fa.onnx.json')
                   if not (self.assets / p).is_file()]
        return {'ready': not missing, 'missing': missing, 'asr': 'faster-whisper/base', 'tts': 'Piper (fa/en)'}

    def synthesize(self, text, language):
        key = (language, text)
        with self.lock:
            if key in self.cache:
                self.cache.move_to_end(key)
                return self.cache[key]
            try:
                if language not in self.voices:
                    from piper import PiperVoice
                    self.voices[language] = PiperVoice.load(self.assets / f'{language}.onnx')
                out = BytesIO()
                with wave.open(out, 'wb') as wav:
                    self.voices[language].synthesize_wav(text, wav)
                self.cache[key] = out.getvalue()
                if len(self.cache) > 35:
                    self.cache.popitem(last=False)
                return self.cache[key]
            except (ImportError, OSError, RuntimeError, ValueError) as exc:
                raise Problem(503, 'tts_unavailable', 'صدای آفلاین آماده نیست؛ نصب مدل‌های گفتاری را بررسی کنید.') from exc

    def transcribe(self, data, language):
        if not data:
            raise Problem(422, 'empty_audio', 'فایل صوتی خالی است.')
        if len(data) > MAX_AUDIO_BYTES:
            raise Problem(413, 'audio_too_large', 'حجم نوبت صوتی بیش از حد مجاز است.')
        try:
            decoded = subprocess.run(['ffmpeg', '-hide_banner', '-loglevel', 'error', '-nostdin',
                                      '-protocol_whitelist', 'pipe', '-i', 'pipe:0', '-map', '0:a:0',
                                      '-ac', '1', '-ar', '16000', '-t', str(MAX_SECONDS+0.1), '-f', 's16le', 'pipe:1'],
                                     input=data, capture_output=True, timeout=10, check=True).stdout
        except FileNotFoundError as exc:
            raise Problem(503, 'decoder_unavailable', 'FFmpeg نصب نشده است.') from exc
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc:
            raise Problem(422, 'audio_unreadable', 'فایل صوتی خوانده نشد. WebM، Ogg، M4A یا WAV معتبر بفرستید.') from exc
        if len(decoded) > 16000*2*MAX_SECONDS:
            raise Problem(413, 'audio_too_long', f'هر نوبت صوتی حداکثر {MAX_SECONDS} ثانیه است.')
        if len(decoded) < 16000//2:
            return Utterance('', 'silence')
        try:
            import numpy as np
            signal = np.frombuffer(decoded, dtype='<i2').astype('float32') / 32768
            if np.sqrt(np.mean(signal ** 2)) < 0.0015:
                return Utterance('', 'silence')
            with self.lock:
                if self.asr is None:
                    from faster_whisper import WhisperModel
                    if not (self.assets / 'whisper/model.bin').is_file():
                        raise FileNotFoundError('whisper/model.bin')
                    self.asr = WhisperModel(str(self.assets / 'whisper'), device='cpu', compute_type='int8',
                                            cpu_threads=self.threads, local_files_only=True)
                segments, _ = self.asr.transcribe(signal, language=language, beam_size=3, temperature=0,
                                                  vad_filter=True, condition_on_previous_text=False,
                                                  word_timestamps=True)
                segments = list(segments)
            text = ' '.join(s.text.strip() for s in segments if s.text.strip())
            if not text or not re.search(r'\w', text):
                return Utterance('', 'silence')
            scores = [float(w.probability) for s in segments for w in (s.words or [])]
            score = min(scores) if scores else 0.0
            uncertain = score < 0.30 or any(s.avg_logprob < -0.85 or s.no_speech_prob > 0.60 for s in segments)
            return Utterance(text, 'uncertain' if uncertain else 'clear', round(score, 3))
        except (ImportError, OSError, RuntimeError, ValueError) as exc:
            raise Problem(503, 'asr_unavailable', 'مدل تبدیل صدا به متن آماده نیست؛ نصب مدل را بررسی کنید.') from exc
