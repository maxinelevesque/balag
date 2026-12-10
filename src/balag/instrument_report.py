"""Worker-only score-addressed bank diagnostics; finite proxies, never labels."""
import os
from fractions import Fraction
from pathlib import Path

from . import jobs
from .errors import BalagError
from .project import load


def build(directory, output):
    if os.environ.get('BALAG_AUDIO_WORKER') != '1':
        raise BalagError('Bank diagnostics run on an explicitly opted-in audio worker.')
    from .runtime import audio_job
    from .analysis import _audio_modules, _band_energy, _levels, _rms_series
    from .music_io import publish_json
    with audio_job(), jobs._locked(directory) as root:
        request = jobs._request(root)
        project = load(root/'source')
        if (len(project.tracks) != 1 or request['selection']['bars'] != [1, project.config['bars']]
                or request['selection']['solo'] is not None):
            raise BalagError('Bank diagnostics require a complete one-track canonical bank selection.')
        notes = project.tracks[0].get('notes', [])
        if not 1 <= len(notes) <= 64 or any(n['id'] != f'bank-{i+1}' for i,n in enumerate(notes)):
            raise BalagError('Bank diagnostics need the bounded workbench note sequence.')
        receipt = jobs._stage(root, 'render', request, None)
        if receipt is None:
            raise BalagError('Bank diagnostics need verified canonical audio.')
        np, sf, signal = _audio_modules()
        path = root/'objects'/receipt['object']/'mix.wav'
        audio, rate = sf.read(path, dtype='float64', always_2d=True)
        if audio.shape != (request['geometry']['frames'], 2) or not np.isfinite(audio).all():
            raise BalagError('Invalid bank audio geometry or nonfinite samples.')
        if 'voicing' in project.tracks[0]:
            plan=project.performed()[project.tracks[0]['id']]
            # A continuing/overlapping voice cannot be attributed to isolated
            # written-note cells. Bind global measurements to explicit ownership.
            record=jobs._seal({'contract':'instrument-performance-bank-report-v1',
                'job_id':request['job_id'],'source_id':request['source_id'],
                'render_receipt_id':receipt['receipt_id'],'mix':receipt['files']['mix.wav'],
                'runtime':receipt['runtime'],'execution_id':plan.execution_identity,
                'allocation':(plan.mechanical.describe() if hasattr(plan,'mechanical') else plan.connected.describe()),
                'global_audio':{**_levels(audio,np),'band_energy':_band_energy(audio,rate,np,signal)},
                'method':'Whole-bank RMS/peak/crest and per-channel Welch band ratios, bound '
                         'to the complete written/performed/allocation plan.',
                'limitations':'Overlapping, connected and coupled physical voices are not isolated note measurements. '
                              'Allocation counts are planned, not measured server node counts. '
                              'No attack/decay constant, realism, quality or preference claim.'},'report_id')
            return publish_json(record,Path(output))
        rows = []
        for index, note in enumerate(notes):
            at = project.musical_time.seconds_at(float(Fraction(*note['at_q'])))
            end = project.musical_time.seconds_at(float(Fraction(*note['at_q'])+Fraction(*note['duration_q'])))
            limit = (project.musical_time.seconds_at(float(Fraction(*notes[index+1]['at_q'])))
                     if index+1 < len(notes) else project.duration_seconds)
            first, gate, last = (round(t*rate) for t in (at, end, limit))
            if not 0 <= first < gate <= last <= len(audio):
                raise BalagError('Bank notes must be ordered, nonoverlapping and inside audio geometry.')
            cell = audio[first:last]
            times, rms, _ = _rms_series(audio[first:gate], rate, np)
            def energy(a, b):
                part = audio[max(first,a):min(last,b)]
                return float(np.sqrt(np.mean(part*part))) if len(part) else None
            rows.append({'id': note['id'], 'pitch': note['pitch'], 'touch': note.get('touch', 1),
                         'gate_q': note['duration_q'], 'file_frames': [first, last],
                         'gate_end_frame': gate, **_levels(cell, np),
                         'gate_rms_peak_seconds': float(times[int(np.argmax(rms))]) if len(rms) else None,
                         'first_50ms_rms': energy(first, first+round(0.05*rate)),
                         'last_gate_50ms_rms': energy(max(first,gate-round(0.05*rate)), gate),
                         'first_release_100ms_rms': energy(gate, gate+round(0.1*rate)),
                         'band_energy': _band_energy(cell, rate, np, signal)})
        record = jobs._seal({'contract': 'instrument-bank-report-v1', 'job_id': request['job_id'],
            'source_id': request['source_id'], 'render_receipt_id': receipt['receipt_id'],
            'mix': receipt['files']['mix.wav'], 'runtime': receipt['runtime'], 'notes': rows,
            'method': '10ms gate RMS peak-time proxy; 50ms onset/end-gate and 100ms release RMS; '
                      'per-channel Welch band ratios. Cell ends at next written onset or full-bank end.',
            'limitations': 'Written gate/onset coordinates, not detected acoustic attack/decay constants. '
                            'Previous release tails can overlap. No warmth, quality, realism or preference claim.'},
            'report_id')
        return publish_json(record, Path(output))
