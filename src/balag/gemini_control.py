"""Frozen three-input Gemini control, gated by separate private provider approval."""
import copy
import hashlib
import io
import os
import stat
import time
import wave
from datetime import date
from pathlib import Path

from . import gemini_listener as transport
from .bounded_io import read_json, read_regular
from .errors import BalagError
from .listener_spend import read_state, update
from .positive_controls import write_private, words
from .realtime_listener import _safe
from .project import digest

ROOT = Path(__file__).resolve().parents[2]
CONTRACT = ROOT / 'experiments/listener-gemini-control-v1/contract.json'
VERSION = 'gemini-control-core-v1'
CASES = [{'id': 'gemini-' + key, 'input': key} for key in ('speech', 'silence', 'music')]


def _require(value, message):
    if not value:
        raise BalagError(message + ' No new request made.')


def _private(path):
    info = Path(path).lstat()
    _require(stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid()
             and stat.S_IMODE(info.st_mode) == 0o600, 'Private receipt must be your regular mode-600 file.')
    return read_json(path)


def _identity():
    paths = {name: Path(__file__).with_name(name) for name in
             ('gemini_control.py', 'gemini_listener.py', 'bounded_io.py', 'listener_spend.py',
              'listener_audit.py', 'listeners.py', 'project.py', 'positive_controls.py',
              'realtime_listener.py')}
    paths['runner'] = ROOT / 'scripts/gemini_control.py'
    paths['contract'] = CONTRACT
    return {name: hashlib.sha256(read_regular(path, 512 * 1024)).hexdigest()
            for name, path in paths.items()}


def _identifier(plan, case):
    return digest({'plan_hash': plan['plan_hash'], 'case': case,
                   'request': plan['requests'][case['input']]})


def budget_preflight(plan, state=None):
    state = read_state() if state is None else state
    identifiers = {_identifier(plan, case) for case in CASES}
    duplicate = any(c.get('scope_id') == plan['plan_hash'] or c.get('id') in identifiers
                    for c in state['calls'])
    return {'shared_cap_usd': min(5, state['limit_usd']),
            'accounted_upper_usd': round(state['accounted_upper_usd'], 9),
            'ledger_entries': len(state['calls']), 'scope_cap_usd': .1,
            'whole_block_reservation_usd': plan['total_reservation_usd'],
            'already_reserved_or_attempted': duplicate,
            'fits': (plan['total_reservation_usd'] <= .1
                     and state['accounted_upper_usd'] + plan['total_reservation_usd'] <= min(5, state['limit_usd'])),
            'provider_approval_supplied': False, 'execution_allowed': False}


def build_plan(input_paths, speech_preparation, music_preparation):
    contract = read_json(CONTRACT)
    profile = transport.profile()
    _require(contract['version'] == VERSION and contract['cases'] == CASES and contract['call_limit'] == 3
             and contract['maximum_additional_accounted_usd'] == .1 and contract['shared_total_limit_usd'] == 5
             and contract['instruction'] == transport.INSTRUCTION and contract['question'] == transport.QUESTION
             and contract['model'] == profile['model'] and contract['api_revision'] == profile['api_revision']
             and contract['output_tokens'] == 256 and contract['timeout_seconds'] == 60,
             'Prospective contract and transport profile differ.')
    _require(set(input_paths) == {'speech', 'silence', 'music'}, 'All three fixed input paths are required.')
    for name, expected in contract['evidence_file_sha256'].items():
        _require(not Path(name).is_absolute() and '..' not in Path(name).parts,
                 'Invalid evidence reference.')
        _require(hashlib.sha256(read_regular(ROOT / name, 512 * 1024)).hexdigest() == expected,
                 'Existing evidence changed.')
    qa = read_json(ROOT / 'experiments/listener-music-context-20261116-v1/human-qa-summary.json')
    for key in ('speech', 'music'):
        spec = contract['inputs'][key]
        _require(qa['inputs'][key]['human_confirmed'] is True
                 and qa['inputs'][key]['pcm_sha256'] == spec['pcm_sha256']
                 and qa['inputs'][key]['prep_id'] == spec['prep_id']
                 and qa['normalized_qa_receipt_digests'][key] == spec['normalized_qa_receipt_digest'],
                 'Existing limited human QA does not bind this input.')
    for key, path in (('speech', speech_preparation), ('music', music_preparation)):
        _require(hashlib.sha256(read_regular(path, 128 * 1024)).hexdigest()
                 == contract['inputs'][key]['preparation_receipt_sha256'], 'Preparation receipt differs.')
    reference = read_json(speech_preparation)['expected_spoken_words']
    _require(digest(reference) == contract['inputs']['speech']['private_transcript_reference_digest'],
             'Private speech reference differs.')
    pcms, inputs, requests = {}, {}, {}
    for key in ('speech', 'silence', 'music'):
        raw = read_regular(input_paths[key], 768000 + 4096)
        spec = contract['inputs'][key]
        try:
            with wave.open(io.BytesIO(raw), 'rb') as audio:
                _require((audio.getnchannels(), audio.getsampwidth(), audio.getframerate(), audio.getcomptype())
                         == (1, 2, 24000, 'NONE'), 'Input is not canonical mono PCM16/24 kHz.')
                frames = audio.getnframes()
                pcm = audio.readframes(frames)
        except (wave.Error, EOFError):
            raise BalagError('Cannot read the fixed canonical WAV; no request made.') from None
        _require(frames == spec['frames'] and len(pcm) == frames * 2 == spec['bytes']
                 and hashlib.sha256(raw).hexdigest() == spec['source_wav_sha256']
                 and hashlib.sha256(pcm).hexdigest() == spec['pcm_sha256'], 'Fixed input WAV/PCM differs.')
        if key == 'silence':
            _require(not any(pcm), 'Silence control contains nonzero samples.')
        pcms[key] = pcm
        inputs[key] = {k: spec[k] for k in ('pcm_sha256', 'source_wav_sha256', 'frames', 'bytes')}
        requests[key] = transport.request_manifest(pcm, contract['question'])
    total = round(sum(transport.reservation(len(pcm), contract['question'])['reserved_usd']
                      for pcm in pcms.values()), 9)
    _require(total == contract['reservation']['total_reserved_usd'], 'Whole-block reservation differs.')
    body = {'version': VERSION, 'contract_sha256': hashlib.sha256(read_regular(CONTRACT, 128 * 1024)).hexdigest(),
            'profile': profile, 'cases': copy.deepcopy(CASES), 'inputs': inputs, 'requests': requests,
            'qa_receipt_digests': qa['normalized_qa_receipt_digests'],
            'private_reference_digest': digest(reference), 'total_reservation_usd': total,
            'stage_cap_usd': .1, 'shared_cap_usd': 5, 'implementation_sha256': _identity()}
    return {**body, 'plan_hash': digest(body)}, pcms, reference


def freeze(plan, output):
    path = Path(output) / 'freeze.json'
    if path.exists() or path.is_symlink():
        _require(read_json(path, 512 * 1024) == plan, 'Existing freeze differs; create a new prospective version.')
    else:
        write_private(path, plan)


def validate_approval(plan, path):
    approval = _private(path)
    try:
        date.fromisoformat(approval['authorization_date'])
    except (KeyError, ValueError, TypeError):
        raise BalagError('Provider approval requires an ISO date; no request made.') from None
    _require(approval.get('kind') == 'gemini-control-spending-authorization'
             and approval.get('approved_by_user') is True and approval.get('provider') == 'google-gemini'
             and approval.get('plan_hash') == plan['plan_hash']
             and approval.get('maximum_additional_accounted_usd') == .1
             and approval.get('shared_total_limit_usd') == 5
             and approval.get('input_pcm_sha256') == {k: v['pcm_sha256'] for k, v in plan['inputs'].items()}
             and approval.get('qa_receipt_digests') == plan['qa_receipt_digests'],
             'Separate plan/input/QA-bound Gemini approval is missing or mismatched.')
    return approval


def execute(plan, pcms, reference, output, approval_path, *, describer=None):
    plan, reference = copy.deepcopy(plan), copy.deepcopy(reference)
    pcms = {key: bytes(value) for key, value in pcms.items()}
    output = Path(output)
    _require(read_json(output / 'freeze.json', 512 * 1024) == plan, 'Matching frozen plan is required.')
    _require(plan['implementation_sha256'] == _identity()
             and digest({k: v for k, v in plan.items() if k != 'plan_hash'}) == plan['plan_hash'],
             'Frozen plan or implementation changed.')
    contract = read_json(CONTRACT)
    _require(plan['contract_sha256'] == hashlib.sha256(read_regular(CONTRACT, 128 * 1024)).hexdigest()
             and plan['profile'] == transport.profile() and plan['cases'] == CASES,
             'Frozen provider profile/contract/case order differs.')
    _require(set(pcms) == set(plan['inputs']) and all(hashlib.sha256(pcms[k]).hexdigest()
             == plan['inputs'][k]['pcm_sha256'] for k in pcms)
             and digest(reference) == plan['private_reference_digest'], 'Frozen input/reference differs.')
    for key, pcm in pcms.items():
        _require(plan['inputs'][key] == {k: contract['inputs'][key][k] for k in
                 ('pcm_sha256', 'source_wav_sha256', 'frames', 'bytes')}
                 and plan['requests'][key] == transport.request_manifest(pcm, contract['question']),
                 'Frozen input/request differs from the prospective contract.')
    _require(not (output / 'results.json').exists(), 'This block already has results; no retry or replay.')
    approval = validate_approval(plan, approval_path)
    key = os.environ.get('GEMINI_API_KEY')
    _require(bool(key), 'GEMINI_API_KEY is absent; use a private binding after provider approval.')
    def reserve(state):
        check = budget_preflight(plan, state)
        _require(check['fits'] and not check['already_reserved_or_attempted'], 'Block budget/replay gate failed.')
        for case in CASES:
            allowance = transport.reservation(len(pcms[case['input']]), transport.QUESTION)['reserved_usd']
            state['calls'].append({'id': _identifier(plan, case), 'provider': 'google-gemini', 'model': transport.MODEL,
                'scope_id': plan['plan_hash'], 'scope_limit_usd': .1, 'transport': VERSION,
                'attempted': False, 'status': 'reserved', 'timestamp': time.time(), 'accounted_upper_usd': allowance})
        state['accounted_upper_usd'] = sum(c['accounted_upper_usd'] for c in state['calls'])
    update(reserve)
    results = {'version': VERSION, 'plan_hash': plan['plan_hash'], 'approval_digest': digest(approval), 'trials': []}
    try:
        write_private(output / 'results.json', results)
        for case in CASES:
            request_id = _identifier(plan, case)
            allowance = transport.reservation(len(pcms[case['input']]), transport.QUESTION)['reserved_usd']
            def attempted(state):
                row = next(c for c in state['calls'] if c['id'] == request_id and c.get('scope_id') == plan['plan_hash'])
                row.update(attempted=True, timestamp=time.time())
            update(attempted)
            try:
                outcome = (describer or transport.describe)(pcms[case['input']], transport.QUESTION, key=key)
                _require(isinstance(outcome, dict) and 'core_error' in outcome, 'Malformed transport outcome.')
                outcome = _safe(outcome, key)
            except (Exception, KeyboardInterrupt):
                outcome = {'core_error': 'transport_error_or_cancellation', 'usage': None, 'text': None}
            usage = outcome.get('usage')
            valid = (isinstance(usage, dict) and all(type(usage.get(k)) is int and usage[k] >= 0
                     for k in ('input_tokens', 'output_tokens', 'total_tokens'))
                     and usage['total_tokens'] == usage['input_tokens'] + usage['output_tokens']
                     and usage['input_tokens'] > 0 and usage['output_tokens'] > 0)
            cost = ((usage['input_tokens'] * 1.5 + usage['output_tokens'] * 7.5) / 1_000_000) if valid else allowance
            if outcome.get('core_error'):
                cost = max(cost, allowance)
            text = outcome.get('text')
            observed = None
            if case['input'] == 'speech' and isinstance(text, str):
                tokens = words(text)
                observed = any(tokens[i:i+len(reference)] == reference
                               for i in range(len(tokens)-len(reference)+1))
            trial = {**case, 'request_hash': request_id, 'outcome': outcome,
                     'accounted_upper_usd': cost, 'reservation_usd': allowance,
                     'accounting_basis': ('reported usage including thoughts' if valid and not outcome.get('core_error')
                                          else 'at least reservation retained for failed/unknown attempt'),
                     'expected_tokens_contiguous_in_selected_final': observed,
                     'cached': False, 'semantic_review': 'pending root review; not an accuracy score'}
            results['trials'].append(trial)
            # Preserve the completed reply even if the following ledger write fails.
            save_error = None
            try:
                write_private(output / 'results.json', results)
            except OSError as error:
                save_error = error
            def settle(state):
                row = next(c for c in state['calls'] if c['id'] == request_id and c.get('scope_id') == plan['plan_hash'])
                row.update(status='failed' if outcome.get('core_error') else 'complete',
                           accounted_upper_usd=cost, response=trial)
                state['accounted_upper_usd'] = sum(c['accounted_upper_usd'] for c in state['calls'])
            update(settle)
            if save_error is not None:
                raise save_error
            if outcome.get('core_error') or not valid or cost > allowance or usage['output_tokens'] > 256:
                results['stopped'] = case['id']
                break
    finally:
        def release(state):
            for row in state['calls']:
                if row.get('scope_id') == plan['plan_hash'] and not row.get('attempted'):
                    row.update(status='not_attempted', accounted_upper_usd=0)
            state['accounted_upper_usd'] = sum(c['accounted_upper_usd'] for c in state['calls'])
        update(release)
        state = read_state()
        results['ledger_after'] = {'accounted_upper_usd': round(state['accounted_upper_usd'], 9),
                                  'ledger_entries': len(state['calls']), 'shared_cap_usd': min(5, state['limit_usd'])}
        write_private(output / 'results.json', results)
    return results
