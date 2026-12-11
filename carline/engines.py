import json
import re

import httpx
from pydantic import ValidationError

from .domain import Decision, Extraction, Quote, clean, hard_policy


class EngineError(Exception):
    pass


class GapEngine:
    def __init__(self, config):
        self.model = config.model
        self.client = httpx.Client(base_url=config.base_url + '/', timeout=httpx.Timeout(35, connect=8),
                                   headers={'Authorization': 'Bearer ' + config.api_key}, follow_redirects=False)

    def close(self):
        self.client.close()

    def _request(self, prompt, payload, shape):
        try:
            response = self.client.post('chat/completions', json={
                'model': self.model, 'temperature': 0, 'max_tokens': 768,
                'messages': [{'role': 'system', 'content': prompt},
                             {'role': 'user', 'content': json.dumps(payload, ensure_ascii=False)}],
            })
            if response.status_code >= 300:
                raise EngineError(f'GapGPT HTTP {response.status_code}')
            content = response.json()['choices'][0]['message']['content']
            if not isinstance(content, str) or len(content) > 8000:
                raise EngineError('Unexpected response content')
            content = re.sub(r'^```(?:json)?\s*([\s\S]*?)\s*```$', r'\1', content.strip())
            return shape.model_validate_json(content)
        except (httpx.HTTPError, ValidationError, KeyError, IndexError, ValueError, TypeError) as exc:
            raise EngineError(type(exc).__name__) from exc

    def decide(self, prompt, payload):
        return self._request(prompt.dialogue, payload, Decision)

    def extract(self, prompt, payload):
        return self._request(prompt.extraction, payload, Extraction)


# Deliberately limited offline demo; never used as an implicit GapGPT fallback.
MAKES = r'Toyota|Honda|Hyundai|Kia|BMW|Nissan|Ford|Tesla|Volkswagen|Peugeot|Mazda|تویوتا|هوندا|هیوندای|کیا|بی ام و|نیسان|مزدا|پژو'
MODELS = r'Corolla|Prius|Camry|Civic|Elantra|Sportage|Tucson|Model 3|Pride|کرولا|پریوس|کمری|سیویک|النترا|اسپورتیج|توسان|پراید|دنا|سمند|۲۰۶|۲۰۷'
BODIES = r'compact SUV|compact hatchback|SUV|sedan|hatchback|pickup truck|station wagon|شاسی بلند|شاسی‌بلند|هاچ بک|هاچ‌بک|سدان|وانت'
BUDGETS = r'(?:under|up to|around|at most)?\s*(?:[$€£]\s*|(?:حدود|زیر|تا)\s*)?(?:[\d,.]+|(?:[a-z]+[- ]?){1,5})\s*(?:thousand dollars|thousand euros|dollars|euros|million rials|میلیون تومان|میلیارد تومان)|(?:[$€£]\s*)[\d,.]+'
NONE = re.compile(r"\b(?:no (?:car )?preference|don t have (?:a|any) preference|no particular car)\b|ترجیح خاصی ندارم|فرقی (?:نداره|ندارد)|خودروی خاصی مد نظرم نیست")
END = re.compile(r"\b(?:that s all|thanks|thank you|goodbye|end the call|nothing (?:else|to add)|no that s it)\b|همین(?:ه| بود)?$|خداحافظ|چیزی ندارم|ممنون")
DUBIOUS = re.compile(r"\b(?:not sure|can t remember|maybe|don t know|unclear|didn t say|not a)\b|مطمئن نیستم|اسمش (?:یادم نیست|رو نمی‌دونم)|نه .* نمی")


def quote(pattern, turn):
    m = re.search(r'(?<!\w)(?:' + pattern + r')(?!\w)', turn['text'], re.I)
    if m:
        value = m[0].strip(' ,.،')
        if value:
            return Quote(turn=turn['seq'], quote=value)
    return None


class MockEngine:
    def close(self):
        pass

    def decide(self, prompt, payload):
        turns = payload['turns']
        if not turns or turns[-1]['role'] != 'caller':
            return Decision(action='clarify')
        text = clean(turns[-1]['text'])
        action = hard_policy(text)
        if action:
            return Decision(action=action)
        if NONE.search(text):
            return Decision(action='none')
        if END.search(text) and not DUBIOUS.search(text) and turns[-1]['quality'] == 'clear':
            return Decision(action='finish')
        if self.extract(prompt, payload).complete and not DUBIOUS.search(text):
            return Decision(action='acknowledge')
        return Decision(action='clarify')

    def extract(self, prompt, payload):
        candidate = {}
        positive = False
        for turn in payload['turns']:
            if turn['role'] != 'caller':
                continue
            text = clean(turn['text'])
            if hard_policy(text) == 'opt-out':
                return Extraction(intent='opt-out', complete=False)
            if hard_policy(text) == 'refuse':
                return Extraction(intent='unclear', complete=False)
            if turn['quality'] != 'clear':
                continue
            if NONE.search(text):
                return Extraction(intent='none', complete=False)
            if DUBIOUS.search(text) or re.search(r'\bor\b| یا ', text):
                candidate, positive = {}, False
                continue
            fields = {key: value for key, pattern in [('make', MAKES), ('body_type', BODIES), ('model', MODELS),
                                                       ('budget', BUDGETS)] if (value := quote(pattern, turn))}
            if not fields:
                continue
            if fields.keys() & {'make', 'model', 'body_type'}:
                affirmative = re.search(r'\b(?:prefer|want|like|would choose|would pick|actually|instead)\b|ترجیح|دوست دارم|می خوام|میخوام', text)
                exact_car = len(text.split()) <= 5 and all(t in ' '.join(clean(v.quote) for v in fields.values()).split() for t in text.split())
                if not affirmative and not exact_car:
                    continue
                if positive and (fields.get('make') or fields.get('model') or re.search(r'\b(?:actually|instead)\b|در واقع', text)):
                    candidate = {}
                positive = True
            candidate.update(fields)
        if positive:
            return Extraction(intent='prefer', complete=True, **candidate)
        return Extraction(intent='unclear', complete=False)
