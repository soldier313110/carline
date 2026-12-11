from dataclasses import dataclass
import logging

from .domain import Intent, IntentKind, REPLIES, hard_policy
from .engines import EngineError
from .prompts import active_prompt, load_prompt
from .store import Problem, now_utc, timestamp

logger = logging.getLogger(__name__)
FIELDS = ('make', 'body_type', 'model', 'budget')
MAX_TURNS = 8


@dataclass(frozen=True)
class Utterance:
    text: str
    quality: str = 'clear'
    score: float | None = None
    channel: str = 'audio'


class Survey:
    def __init__(self, store, engine, mode, model, clock=now_utc):
        self.store, self.engine, self.mode, self.model, self.clock = store, engine, mode, model, clock

    def start(self, phone):
        return self.store.detail(self.store.start_call(phone, active_prompt(), self.mode, self.model, self.clock(), REPLIES))

    def job(self, source='daily'):
        return self.store.run_job(active_prompt(), self.mode, self.model, self.clock(), source, REPLIES)

    def _snapshot(self, key, rev):
        self.store.maintain(self.clock())
        call = self.store.detail(key)
        if call['status'] != 'active' or call['revision'] != rev:
            raise Problem(409, 'stale_call', 'تماس تغییر کرده یا پایان یافته است. آن را دوباره باز کنید.')
        if (call['engine'], call['engine_model']) != (self.mode, self.model):
            raise Problem(409, 'engine_changed', 'موتور تماس تغییر کرده است؛ تماس قدیمی قابل ادامه نیست.')
        prompt = load_prompt(call['prompt_version'])
        if prompt.digest != call['prompt_digest']:
            raise Problem(409, 'prompt_changed', 'نسخهٔ پرامپت این تماس تغییر کرده است.')
        return call, prompt

    @staticmethod
    def _payload(call, turns):
        return {'language': call['language'], 'clarifications_used': call['clarifications'],
                'turns': [{k: t.get(k) for k in ('seq', 'role', 'text', 'quality', 'action')} for t in turns]}

    def _extract(self, call, prompt, turns, action, end_reason):
        fallback = Intent(phone=call['phone'], intent=IntentKind.UNCLEAR)
        callers = [t for t in turns if t['role'] == 'caller']
        hard = {hard_policy(t['text']) for t in callers}
        if 'opt-out' in hard or action == 'opt-out':
            return Intent(phone=call['phone'], intent=IntentKind.OPT_OUT), {}, 'opt-out', 'caller_opt_out'
        if 'refuse' in hard or action == 'refuse':
            return fallback, {}, 'refused', 'out_of_scope'
        if not any(t['text'] for t in callers):
            return fallback, {}, 'blocked', 'no_answer'
        if end_reason == 'engine_unavailable':
            return fallback, {}, 'blocked', end_reason
        try:
            result = self.engine.extract(prompt, self._payload(call, turns))
        except EngineError as exc:
            logger.warning('Extraction unavailable: %s', exc)
            return fallback, {}, 'blocked', 'extraction_unavailable'
        if result.intent == 'opt-out' and not result.complete and not any(getattr(result, field) for field in FIELDS):
            return Intent(phone=call['phone'], intent=IntentKind.OPT_OUT), {}, 'opt-out', 'caller_opt_out'
        if action == 'none' or result.intent == 'none':
            if result.intent == 'none' and not result.complete and not any(getattr(result, field) for field in FIELDS):
                return Intent(phone=call['phone'], intent=IntentKind.NONE), {}, 'blocked', 'no_preference'
            return fallback, {}, 'blocked', 'conflicting_extraction'
        if end_reason == 'unresolved' or (callers[-1]['quality'] != 'clear') or (turns[-1]['action'] == 'clarify'):
            return fallback, {}, 'blocked', 'unresolved'
        if result.intent != 'prefer' or not result.complete:
            return fallback, {}, 'blocked', 'unresolved'
        values, evidence = {}, {}
        for name in FIELDS:
            quote = getattr(result, name)
            if quote is None:
                continue
            source = next((t for t in callers if t['seq'] == quote.turn and t['quality'] == 'clear'), None)
            # Require a whole-token, verbatim quote in a caller turn; never accept agent text or repairs.
            if source is None or not _contains_quote(source['text'], quote.quote):
                return fallback, {}, 'blocked', 'unsupported_evidence'
            values[name] = quote.quote
            evidence[name] = quote.model_dump()
        if not values.keys() & {'make', 'body_type', 'model'}:
            return fallback, {}, 'blocked', 'missing_vehicle'
        media_reason = 'verified_evidence' if any(t['channel'] == 'audio' for t in callers) else 'verified_text_evidence'
        return Intent(phone=call['phone'], intent=IntentKind.PREFER, complete=True, **values), evidence, 'passed', media_reason

    def turn(self, key, revision, utterance):
        call, prompt = self._snapshot(key, revision)
        text = utterance.text.strip()[:900]
        quality = utterance.quality if text else 'silence'
        history = [*call['transcript']]
        caller = {'seq': len(history)+1, 'role': 'caller', 'text': text, 'quality': quality, 'action': None, 'channel': utterance.channel}
        history.append(caller)
        action = hard_policy(text)
        reason = None
        if not action:
            if quality != 'clear':
                action = 'clarify'
            else:
                try:
                    action = self.engine.decide(prompt, self._payload(call, history)).action
                except EngineError as exc:
                    logger.warning('Dialogue unavailable: %s', exc)
                    action, reason = 'unclear', 'engine_unavailable'
        if action == 'clarify' and call['clarifications']:
            action, reason = 'unclear', 'unresolved'
        if action in {'acknowledge', 'clarify'} and revision + 1 >= MAX_TURNS:
            action, reason = 'unclear', 'unresolved'
        # Mark the most recent clarification as unresolved until there is clear affirmative follow-up.
        if action == 'finish' and call['transcript'][-1]['action'] == 'clarify':
            reason = 'unresolved'
        reply = {'seq': caller['seq']+1, 'role': 'agent', 'text': REPLIES[call['language']][action], 'quality': None,
                 'action': action, 'channel': 'tts'}
        history.append(reply)
        finished = action not in {'acknowledge', 'clarify'}
        result = self._extract(call, prompt, history, action, reason) if finished else None
        if result and result[0].intent == IntentKind.OPT_OUT and action != 'opt-out':
            reply.update(action='opt-out', text=REPLIES[call['language']]['opt-out'])
        now = self.clock()
        with self.store.connection(write=True) as con:
            latest = self.store.current(con, key, revision)
            self.store.append(con, key, caller['seq'], 'caller', text, timestamp(now), utterance.channel, quality, utterance.score)
            self.store.append(con, key, reply['seq'], 'agent', reply['text'], timestamp(now), 'tts', action=reply['action'])
            if result:
                intent, evidence, gate, why = result
                self.store.finish_locked(con, latest, now, intent.model_dump(mode='json'), evidence, gate, why, 'conversation',
                                         any(t['text'] for t in history if t['role'] == 'caller'))
            else:
                con.execute('UPDATE calls SET revision=revision+1,clarifications=clarifications+?,last_activity=? WHERE id=?',
                            (int(action == 'clarify'), timestamp(now), key))
        return self.store.detail(key)

    def hangup(self, key, revision):
        call, prompt = self._snapshot(key, revision)
        intent, evidence, gate, why = self._extract(call, prompt, call['transcript'], 'finish', None)
        with self.store.connection(write=True) as con:
            latest = self.store.current(con, key, revision)
            self.store.finish_locked(con, latest, self.clock(), intent.model_dump(mode='json'), evidence, gate, why, 'hangup',
                                     any(t['role'] == 'caller' and t['text'] for t in call['transcript']))
        return self.store.detail(key)


def _contains_quote(text, quote):
    import re
    return bool(re.search(r'(?<!\w)' + re.escape(quote) + r'(?!\w)', text, flags=re.IGNORECASE))
