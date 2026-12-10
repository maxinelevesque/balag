"""Keyless planning/freeze by default; execution needs separate private Gemini approval."""
import argparse
import json
from pathlib import Path

from balag import gemini_control as control
from balag.errors import BalagError


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ('speech', 'silence', 'music', 'speech-preparation', 'music-preparation'):
        parser.add_argument('--' + key, type=Path, required=True)
    parser.add_argument('--output-dir', type=Path)
    parser.add_argument('--approval', type=Path)
    actions = parser.add_mutually_exclusive_group()
    actions.add_argument('--freeze', action='store_true')
    actions.add_argument('--execute', action='store_true')
    args = parser.parse_args(argv)
    try:
        plan, pcms, reference = control.build_plan({key: getattr(args, key) for key in ('speech', 'silence', 'music')},
                                                 args.speech_preparation, args.music_preparation)
        if args.freeze or args.execute:
            if args.output_dir is None:
                raise BalagError('--output-dir is required to freeze or execute.')
        if args.execute:
            if args.approval is None:
                raise BalagError('Separate Gemini spending approval is pending; no key read or request made.')
            result = control.execute(plan, pcms, reference, args.output_dir, args.approval)
            print(json.dumps({'plan_hash': plan['plan_hash'], 'cases': len(result['trials']),
                              'stopped': result.get('stopped'), 'ledger_after': result['ledger_after']}))
            return 1 if result.get('stopped') else 0
        if args.freeze:
            control.freeze(plan, args.output_dir)
        print(json.dumps({'plan': plan, 'budget_preflight': control.budget_preflight(plan),
                          'execution_allowed': False, 'gate': 'Separate Gemini approval and private key pending'}, indent=2))
        return 0
    except (BalagError, OSError, ValueError, KeyError, TypeError) as error:
        print(json.dumps({'error': str(error) if isinstance(error, BalagError)
                          else 'Cannot verify bounded Gemini control files; no automatic retry.'}))
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
