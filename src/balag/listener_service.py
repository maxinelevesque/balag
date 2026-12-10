"""Prospective prepared-audio listening: keyless plans, immutable evidence and one cap.

Legacy listeners and executed diagnostics retain their existing identities.
Only this explicit prepared path uses the new request/result contract.
"""
import hashlib
import io
import os
import time
import wave
from pathlib import Path

from .bounded_io import read_regular
from .errors import BalagError
from .listeners import INPUT_USD, OUTPUT_USD
from .listener_spend import read_state as _state, update as _update
from .preparation import inspect_preparation, pcm_info
from .project import digest

VERSION = 'prepared-listener-v1'
INSTRUCTION = ('Listen to the recording itself. Reply in plain text. Describe only audible sounds '
               'and transcribe any intelligible words verbatim. If there is silence or you cannot '
               'make out sounds or words, say so. Do not guess from the question.')
PROVIDERS = ('openai-chat', 'openai-realtime', 'gemini')
OUTPUT_TOKENS = 256


def _wire():
    return {'instruction': INSTRUCTION, 'output_tokens': OUTPUT_TOKENS,
            'timeout_seconds': 60, 'retrieval_timeout_seconds': 5,
            'chat_settings': {'modalities': ['text'], 'max_completion_tokens': OUTPUT_TOKENS,
                              'store': False, 'n': 1, 'stream': False, 'tools': [], 'tool_choice': 'none'},
            'realtime_settings': {'output_modalities': ['text'], 'max_output_tokens': OUTPUT_TOKENS,
                'reasoning': {'effort': 'low'}, 'truncation': 'disabled', 'tools': [], 'tool_choice': 'none',
                'audio': {'input': {'format': {'type': 'audio/pcm', 'rate': 24000},
                                   'turn_detection': None, 'noise_reduction': None, 'transcription': None}}}}


def _identity(provider):
    names = ('listener_service.py', 'bounded_io.py', 'preparation.py', 'listener_audit.py',
             'listeners.py', 'listener_spend.py', 'project.py')
    names += ('gemini_listener.py',) if provider == 'gemini' else ('positive_controls.py', 'realtime_listener.py')
    return {name: hashlib.sha256(read_regular(Path(__file__).with_name(name), 256 * 1024)).hexdigest()
            for name in names}


def _budget(plan, state):
    rows = [c for c in state['calls'] if c.get('id') == plan['request_hash']]
    spent = state['accounted_upper_usd']
    cap = min(5, state['limit_usd'])
    return {'cap_usd': cap, 'accounted_upper_usd': round(spent, 9),
            'reservation_usd': plan['reservation_usd'], 'ledger_entries': len(state['calls']),
            'already_reserved_or_attempted': bool(rows),
            'fits': spent + plan['reservation_usd'] <= cap,
            'provider_spending_approved': plan['provider'] != 'gemini'}


def build_plan(directory, question, *, provider='openai-chat', variant='nominal'):
    if provider not in PROVIDERS or variant not in ('nominal', 'quiet'):
        raise BalagError('Choose openai-chat, openai-realtime or gemini, and nominal or quiet.')
    if not isinstance(question, str) or not question.strip() or len(question.encode()) > 4000:
        raise BalagError('A focused question of 1–4000 UTF-8 bytes is required.')
    receipt_path = Path(directory) / 'preparation.json'
    receipt_bytes = read_regular(receipt_path, 128 * 1024)
    receipt = inspect_preparation(directory)
    path = Path(receipt['audio'][variant])
    raw = read_regular(path, 768000 + 4096)
    info = pcm_info(path)
    if (info != receipt['assets'][variant]['pcm'] or hashlib.sha256(raw).hexdigest() != info['file_sha256']
            or receipt_bytes != read_regular(receipt_path, 128 * 1024)):
        raise BalagError('Prepared audio changed while planning; no request made.')
    with wave.open(io.BytesIO(raw), 'rb') as wav:
        pcm = wav.readframes(wav.getnframes())
    wire = {**_wire(), 'question': question}
    if provider == 'gemini':
        from . import gemini_listener
        model = gemini_listener.profile()['model']
        reserve = gemini_listener.reservation(len(pcm), question)['reserved_usd']
        profile = gemini_listener.profile()
    else:
        model = 'gpt-audio-1.5' if provider == 'openai-chat' else 'gpt-realtime-2.1'
        reserve = ((info['duration_seconds'] * 1000 + len((INSTRUCTION + question).encode()) + 2048)
                   * INPUT_USD + OUTPUT_TOKENS * OUTPUT_USD)
        profile = {'input_usd_per_million': 32, 'output_usd_per_million': 64,
                   'accounting': 'All reported input/output totals at conservative audio rates'}
    identity = {'version': VERSION, 'provider': provider, 'model': model,
                'input': {**info, 'preparation_id': receipt['preparation_id'],
                          'preparation_receipt_sha256': hashlib.sha256(receipt_bytes).hexdigest(),
                          'variant': variant},
                'wire': wire, 'profile': profile, 'reservation_usd': round(reserve, 9),
                'implementation_sha256': _identity(provider)}
    plan = {**identity, 'request_hash': digest(identity)}
    return {**plan, 'budget_preflight': _budget(plan, _state()),
            'execution_requested': False, 'human_qa': 'not supplied by preparation or this plan',
            'qualification': 'experimental-unqualified; not a milestone eligibility result'}, pcm


def execute(directory, question, output, *, provider='openai-chat', variant='nominal',
            runner=None):
    """Only invoked explicitly; never called by planning or legacy requests."""
    plan, pcm = build_plan(directory, question, provider=provider, variant=variant)
    if provider == 'gemini':
        raise BalagError('Gemini execution lacks separate provider spending approval. Planning is available; no key read or request made.')
    output = Path(output)
    if output.exists() or output.is_symlink():
        raise BalagError('Use a new evidence directory; existing output is never overwritten or replayed.')
    key = os.environ.get('OPENAI_API_KEY')
    if not key:
        raise BalagError('OPENAI_API_KEY is absent; use the existing private binding. No request made.')
    from .positive_controls import chat_case, inspect_text, realtime_case, write_private
    from .realtime_listener import _safe, _transport_factory, _usage_cost
    factory = _transport_factory() if provider == 'openai-realtime' and runner is None else None
    request_id = plan['request_hash']

    def reserve(state):
        # Same lock/path as legacy callers, with bounded strict reads under lock.
        check = _budget(plan, state)
        if check['already_reserved_or_attempted']:
            raise BalagError('This prepared request was already reserved/attempted; no retry or replay.')
        if not check['fits']:
            raise BalagError('Prepared listener reservation exceeds the shared budget; no request made.')
        state['calls'].append({'id': request_id, 'provider': provider, 'model': plan['model'],
                               'transport': VERSION, 'timestamp': time.time(), 'attempted': False,
                               'status': 'reserved', 'accounted_upper_usd': plan['reservation_usd']})
        state['accounted_upper_usd'] = sum(c['accounted_upper_usd'] for c in state['calls'])

    output.mkdir(parents=True, exist_ok=False, mode=0o700)
    attempted = claimed = False
    try:
        _update(reserve)
        claimed = True
        write_private(output / 'plan.json', plan)
        def mark(state):
            row = next(c for c in state['calls'] if c['id'] == request_id)
            row.update(attempted=True, timestamp=time.time())
        _update(mark)
        attempted = True
        try:
            if runner is not None:
                outcome = runner(plan['wire'], pcm, key, output)
            elif provider == 'openai-chat':
                outcome = chat_case(plan['wire'], pcm, key)
            else:
                outcome = realtime_case(plan['wire'], pcm, key, factory, output / 'returned')
            outcome = _safe(outcome, key)
            if (not isinstance(outcome, dict) or 'core_error' not in outcome
                    or not isinstance(outcome.get('response_final'), (dict, type(None)))):
                raise ValueError('invalid transport outcome')
        except (Exception, KeyboardInterrupt):
            outcome = {'core_error': 'transport_error_or_cancellation', 'response_final': None,
                       'usage': None, 'text': inspect_text({})}
        # Recompute phase selection from original output; never concatenate commentary.
        text = inspect_text(outcome.get('response_final') or {})
        usage = outcome.get('accounting_usage', outcome.get('usage'))
        cost = _usage_cost(usage)
        if (outcome.get('core_error') in ('multiple_responses', 'unexpected_audio_or_transcription',
                                         'post_response_core_anomaly')
                or (isinstance(usage, dict) and not outcome.get('core_error')
                    and (not usage.get('input_tokens') or not usage.get('output_tokens')))):
            cost = None
        accounted = plan['reservation_usd'] if cost is None else cost
        if outcome.get('core_error') and accounted < plan['reservation_usd']:
            cost = None
            accounted = plan['reservation_usd']
        result = {'schema_version': 1, 'version': VERSION, 'provider': provider,
                  'model': plan['model'], 'request_hash': request_id,
                  'status': ('failed' if outcome.get('core_error') else
                             'completed' if text['inspection']['selection_valid'] else 'invalid_answer'),
                  'input': plan['input'], 'outcome': outcome, 'text': text,
                  'usage': outcome.get('usage'), 'accounted_upper_usd': accounted,
                  'reservation_usd': plan['reservation_usd'],
                  'accounting_basis': 'reservation retained' if cost is None else 'reported totals at audio rates',
                  'reservation_overrun': accounted > plan['reservation_usd'],
                  'cached': False, 'qualification': plan['qualification']}
        def settle(state):
            row = next(c for c in state['calls'] if c['id'] == request_id)
            row.update(status=result['status'], accounted_upper_usd=accounted, response=result)
            state['accounted_upper_usd'] = sum(c['accounted_upper_usd'] for c in state['calls'])
        save_error = None
        try:
            write_private(output / 'result.json', result)
        except OSError as error:
            save_error = error
        _update(settle)
        if save_error is not None:
            raise save_error
        return result
    except BaseException:
        if claimed and not attempted:
            def release(state):
                for row in state['calls']:
                    if row.get('id') == request_id and not row.get('attempted'):
                        row.update(status='not_attempted', accounted_upper_usd=0)
                state['accounted_upper_usd'] = sum(c['accounted_upper_usd'] for c in state['calls'])
            _update(release)
        raise
