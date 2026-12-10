"""Lower balag graphs/events to scsynth NRT. Never boots an audio server."""
import importlib.metadata
import math
import struct
import subprocess
import tempfile
from pathlib import Path

from ..errors import BalagError
from ..project import digest, modulation_specs
from ..runtime import executable, require_memory, run_audio

PREROLL = 0.05
CONTROL_BLOCK_SIZE = 64


def graph_signal(patch, values, ugens):
    """The unchanged graph operations, shared by legacy and explicit hybrids."""
    for node in patch["nodes"]:
        if node["op"] == "circuit_oscillator":
            from .circuit19 import oscillator
            values[node["id"]] = oscillator(patch, node, values, ugens)
            continue
        args = {key: values[value] if isinstance(value, str) else value
                for key, value in node.items() if key not in ("op", "id")}
        op = node["op"]
        if op == "sine":
            value = ugens.SinOsc.ar(frequency=args["frequency"])
        elif op == "saw":
            value = ugens.Saw.ar(frequency=args["frequency"])
        elif op == "noise":
            value = ugens.WhiteNoise.ar()
        elif op == "add":
            value = args["a"] + args["b"]
        elif op == "multiply":
            value = args["a"] * args["b"]
        elif op == "lowpass":
            value = ugens.LPF.ar(source=args["input"], frequency=args["frequency"])
        elif op == "highpass":
            value = ugens.HPF.ar(source=args["input"], frequency=args["frequency"])
        elif op == "tanh":
            value = (math.tanh(args["input"]) if isinstance(args["input"], (float, int))
                     else args["input"].tanh())
        elif op == "pitch_envelope":
            value = ugens.XLine.kr(start=args["start"], stop=args["end"],
                                  duration=args["seconds"])
        values[node["id"]] = value
    return values[patch["output"]]


def control_block_points(lane, quantum_frames=CONTROL_BLOCK_SIZE):
    """Lower source frame knots to control blocks; the last colliding knot wins."""
    by_frame = {}
    for point in lane['points']:
        frame = round(point['frame'] / quantum_frames) * quantum_frames
        by_frame[frame] = point['value']
    points = [{'frame': frame, 'value': value} for frame, value in by_frame.items()]
    if points[0]['frame'] > 0:
        points.insert(0, {'frame': 0, 'value': points[0]['value']})
    return points


class SuperCollider:
    def identity(self):
        version = subprocess.run([executable("scsynth"), "-v"], text=True,
                                 capture_output=True, timeout=10).stdout.strip()
        result = {"backend": "scsynth-nrt", "scsynth": version,
                "supriya": importlib.metadata.version("supriya"),
                "implementation": digest(Path(__file__).read_text()),
                # Imported compiler helpers also lower routes into DSP values.
                # A helper-only fix must not replay an older cached performance.
                "compiler_implementation": digest(
                    (Path(__file__).resolve().parents[1] / 'project.py').read_text()),
                "control_compiler_implementation": digest(
                    (Path(__file__).resolve().parents[1] / 'automation8.py').read_text()),
                "expression_compiler_implementation": digest([
                    (Path(__file__).parent / 'expression9.py').read_text(),
                    (Path(__file__).resolve().parents[1] / 'expression9.py').read_text()]),
                "operator_compiler_implementation": digest([
                    (Path(__file__).parent / 'operators10.py').read_text(),
                    (Path(__file__).resolve().parents[1] / 'operators10.py').read_text(),
                    (Path(__file__).resolve().parents[1] / 'instrument_controls.py').read_text()]),
                'resonance_compiler_implementation': digest([
                    (Path(__file__).parent / 'resonance11.py').read_text(),
                    (Path(__file__).resolve().parents[1] / 'resonance11.py').read_text()]),
                'asset_binding_implementation': digest(
                    (Path(__file__).resolve().parents[1] / 'instrument_assets.py').read_text()),
                'waveform_compiler_implementation': digest([
                    (Path(__file__).parent / 'waveforms12.py').read_text(),
                    (Path(__file__).resolve().parents[1] / 'waveforms12.py').read_text(),
                    (Path(__file__).resolve().parents[1] / 'table_assets12.py').read_text()]),
                'granular_compiler_implementation': digest([
                    (Path(__file__).parent / 'granular13.py').read_text(),
                    (Path(__file__).resolve().parents[1] / 'granular13.py').read_text()]),
                'performance_compiler_implementation': digest([
                    (Path(__file__).parent / 'performance15.py').read_text(),
                    (Path(__file__).parent / 'musical_time.py').read_text(),
                    (Path(__file__).resolve().parents[1] / 'performance15.py').read_text(),
                    (Path(__file__).resolve().parents[1] / 'source15.py').read_text(),
                    (Path(__file__).resolve().parents[1] / 'source21.py').read_text(),
                    (Path(__file__).resolve().parents[1] / 'connected21.py').read_text(),
                    (Path(__file__).resolve().parents[1] / 'poly21.py').read_text(),
                    (Path(__file__).resolve().parents[1] / 'musical_time.py').read_text()]),
                'sampler_compiler_implementation': digest([
                    (Path(__file__).parent / 'sample16.py').read_text(),
                    (Path(__file__).resolve().parents[1] / 'sampler16.py').read_text(),
                    (Path(__file__).resolve().parents[1] / 'sample_map.py').read_text()]),
                'wavetable_numpy': importlib.metadata.version('numpy')}
        from ..circuit_runtime import identity as native_identity
        native = native_identity()
        if native is not None:
            compiler_sources = [
                (Path(__file__).parent / 'circuit17.py').read_text(),
                (Path(__file__).resolve().parents[1] / 'circuit_runtime.py').read_text()]
            if native['contract'] == 'native-circuit-runtime-v2':
                compiler_sources += [(Path(__file__).parent / 'circuit18.py').read_text(),
                    (Path(__file__).resolve().parents[1] / 'circuit18.py').read_text()]
            if native['contract'] == 'native-circuit-runtime-v2' and any(model in native['models'] for model in
                    ('relaxation_oscillator_v1', 'differential_vca_v1', 'rc_envelope_v1')):
                compiler_sources += [(Path(__file__).parent / 'circuit19.py').read_text(),
                    (Path(__file__).resolve().parents[1] / 'circuit19.py').read_text()]
            compiler_sources += [(Path(__file__).parent / 'circuit20.py').read_text(),
                (Path(__file__).resolve().parents[1] / 'circuit20.py').read_text(),
                (Path(__file__).resolve().parents[1] / 'circuit_variation.py').read_text()]
            if native.get('contract') == 'native-circuit-runtime-v2' and any(m in native['models'] for m in ('tine_bank_v1','modal_bank_v1')):
                compiler_sources += [(Path(__file__).parent / 'physical22.py').read_text(),
                    (Path(__file__).resolve().parents[1] / 'source22.py').read_text(),
                    (Path(__file__).resolve().parents[1] / 'keybed22.py').read_text()]
                if 'modal_bank_v1' in native['models']:
                    compiler_sources += [(Path(__file__).resolve().parents[1] / 'modal22.py').read_text(),
                        (Path(__file__).resolve().parents[1] / 'modal_source22.py').read_text()]
            result['native_circuit'] = {'runtime': native, 'compiler_implementation': digest(compiler_sources)}
        return result

    def asset_receipts(self, project, track_ids):
        from .waveforms12 import prepare_tables
        return {track['id']:prepare_tables(project.instruments[track['instrument']],project.root)[1]
            for track in project.tracks if track['id'] in track_ids and
            project.instruments[track['instrument']].get('spectrum',{}).get('kind')=='wavetable'}

    def export_assets(self,project,receipts,output):
        from .waveforms12 import export_assets
        return export_assets(project,receipts,output)

    def render_track(self, project, track_id, output):
        return self._render_track(project, track_id, output)

    def render_performed_track(self, project, track_id, plan, output, *, evidence=None):
        """Explicit performed-track capability for ordinary opt-in source15."""
        return self._render_track(project, track_id, output, performance_plan=plan, performance_evidence=evidence)

    def _render_track(self, project, track_id, output, *, performance_plan=None, performance_evidence=None):
        require_memory()
        track = next(t for t in project.tracks if t['id'] == track_id)
        if 'mechanical' in project.instruments[track['instrument']]:
            from .physical22 import render_track
            return render_track(project,track_id,performance_plan,output,evidence=performance_evidence)
        from supriya import AddAction, Envelope, Options, Score, SynthDefBuilder, ugens
        track = next(t for t in project.tracks if t["id"] == track_id)
        patch = project.instruments[track["instrument"]]
        sample_plan = None
        if 'multisample' in patch:
            if performance_plan is None:
                raise BalagError('Multisample instruments require an explicit performed-track plan.')
            from ..sampler16 import resolve_track
            sample_plan = resolve_track(project, track, performance_plan)
        pitch_capacity = 0
        if performance_plan is not None:
            from .performance15 import validate_raw_plan
            pitch_capacity = validate_raw_plan(project, track, patch, performance_plan)
        owned = project.config['schema_version'] >= 21 and hasattr(performance_plan,'connected')
        stops = {v.attack.id:v.stop_seconds for v in performance_plan.connected.voices} if owned else {}
        oversample = patch.get('quality',{}).get('oversample',1) if 'operators' in patch or project.config['schema_version']>=11 else 1
        processing_rate = project.config['sample_rate'] * oversample
        continuous = {}
        if project.config['schema_version'] >= 8:
            from ..automation8 import control_specs
            continuous = control_specs(project, [track_id],
                **({'musical_time': performance_plan.musical_time} if performance_plan else {})).get(track_id, {})
        # Each track has a separate NRT server. These are its only control buses.
        control_buses = {name: index for index, name in enumerate(sorted(continuous))}
        is_adsr = patch['envelope'].get('type') == 'adsr'
        expressive = project.config['schema_version'] >= 9 or performance_plan is not None
        amplitude_spec = patch['envelope']
        if expressive:
            from ..expression9 import amplitude_envelope, gated, specs
            amplitude_spec = amplitude_envelope(patch)
            is_adsr = gated(patch)
            expression_sources = list(specs(patch, project.config['tempo'])['sources'].values())
            if performance_plan is not None:
                expression_sources.extend(modulation_specs(patch, project.config['tempo']))
            def maximum_rate(source):
                if performance_plan is not None and 'period_beats' in source:
                    return 1 / min(performance_plan.musical_time.spq) / source['period_beats']
                return source.get('rate_hz', 0)
            if any(maximum_rate(source) >= processing_rate / (2 * CONTROL_BLOCK_SIZE)
                   for source in expression_sources):
                raise BalagError('A modulator exceeds this backend control-rate Nyquist; lower its rate or raise sample_rate.')
        controls = {f'p_{name}': spec['default']
                    for name, spec in sorted(patch.get('parameters', {}).items())}
        component_variation = project.config['schema_version'] >= 20 and 'circuit_variation' in patch
        if component_variation:
            from .circuit20 import controls as component_controls
            controls.update(component_controls(patch))
        if performance_plan is not None:
            from .performance15 import pitch_controls
            controls.update(pitch_controls(pitch_capacity))
        if is_adsr:
            controls['gate'] = 1
        if expressive:
            controls.update(touch=1, note_time=0)
        if 'granular' in patch:
            controls.update(grain_seed_position=0, grain_seed_pitch=0, grain_seed_pan=0)
        if sample_plan is not None:
            from .sample16 import controls as sample_controls
            controls.update(sample_controls())
        table_files = []
        if patch.get('spectrum',{}).get('kind')=='wavetable':
            from .waveforms12 import prepare_tables
            table_files, _ = prepare_tables(patch,project.root)
            controls['table_base'] = 0
        with SynthDefBuilder(frequency=110, amplitude=0.1, pan=0, seed=1, buffer_id=0,
                             **controls) as b:
            ugens.RandID.ir(rand_id=0)
            ugens.RandSeed.ir(trigger=1, seed=b["seed"])
            values = {"$frequency": b["frequency"]}
            if pitch_capacity:
                from .performance15 import pitch_frequency
                values['$frequency'] = pitch_frequency(b, ugens, pitch_capacity)
            nominal_frequency = values['$frequency']
            values.update({f'$param:{name}': b[f'p_{name}'] for name in patch.get('parameters', {})})
            values.update({f'$param:{name}': ugens.In.kr(bus=bus, channel_count=1)
                           for name, bus in control_buses.items()})
            for route in modulation_specs(patch, project.config['tempo']):
                target = f'$param:{route["target"]}'
                if performance_plan is None:
                    wave = ugens.SinOsc.kr(frequency=route['rate_hz'],
                                           phase=(route['phase_cycles'] % 1) * 2 * math.pi)
                else:
                    from .musical_time import lfo_position
                    phase = lfo_position({**route, 'time_origin': 'note'},
                        ugens.Sweep.kr(trigger=0, rate=1), b['note_time'], performance_plan.musical_time)
                    wave = (phase * (2 * math.pi)).sin()
                bounds = route['parameter_bounds']
                values[target] = (values[target] + wave * route['depth']).clip(
                    bounds['min'], bounds['max'])
            expression_gain = 1
            if expressive:
                from .expression9 import lower
                expression_gain = lower(patch, project.config['tempo'], project.config['seed'],
                                        b, values, ugens, Envelope,
                                        **({'musical_time': performance_plan.musical_time} if performance_plan else {}))
            physical_envelope = amplitude_spec.get('type') == 'circuit_rc'
            if component_variation:
                from .circuit20 import attach
                attach(patch,b,values,ugens)
            if physical_envelope:
                from .circuit19 import envelope as circuit_envelope
                values['$envelope_v'] = circuit_envelope(amplitude_spec, b['gate'], ugens,values=values,
                                                       free_self=not owned)
            if sample_plan is not None:
                from .sample16 import lower as lower_sample
                signal = lower_sample(patch, b, {**values, '$nominal_frequency': nominal_frequency}, ugens,
                                      Envelope, processing_rate, graph_signal)
            elif 'granular' in patch:
                from .granular13 import lower as lower_granular
                signal = lower_granular(patch,b,values,ugens)
            elif 'spectrum' in patch:
                from .waveforms12 import lower as lower_waveforms
                signal = lower_waveforms(patch,b,values,ugens,processing_rate)
            elif 'excitation' in patch:
                from .resonance11 import lower as lower_resonance
                signal = lower_resonance(patch,b,values,ugens,Envelope,processing_rate)
            elif 'operators' in patch:
                from .operators10 import lower as lower_operators
                signal = lower_operators(patch,b,values,ugens,Envelope,
                    **({'key_frequency': nominal_frequency} if performance_plan is not None else {}))
            elif "sample" in patch:
                signal = ugens.PlayBuf.ar(channel_count=1, buffer_id=b["buffer_id"],
                                         rate=ugens.BufRateScale.kr(buffer_id=b["buffer_id"]) *
                                         (b["frequency"] if performance_plan is None else values['$frequency']) / 440, loop=0)
            else:
                signal = graph_signal(patch, values, ugens)
            if patch.get('body_processors'):
                from .resonance11 import processors
                signal = processors(patch,signal,values,ugens,processing_rate)
            if patch.get('wave_processors'):
                from .waveforms12 import processors as wave_processors
                signal = wave_processors(patch,signal,values,ugens,processing_rate)
            envelope = {name: values[value] if isinstance(value, str) else value
                        for name, value in amplitude_spec.items() if name != 'type'} if amplitude_spec.get('type') not in ('segments', 'circuit_rc') else {}
            if physical_envelope:
                env = 1  # Actual RC voltage biases the VCA; no second amplitude envelope.
            elif expressive and amplitude_spec.get('type') == 'segments':
                from .expression9 import segment_envelope
                env = ugens.EnvGen.ar(envelope=segment_envelope(amplitude_spec, Envelope),
                                      gate=b['gate'] if is_adsr else 1, done_action=0 if owned else 2)
            elif is_adsr:
                env = ugens.EnvGen.ar(envelope=Envelope.adsr(
                    attack_time=envelope['attack'], decay_time=envelope['decay'],
                    sustain=envelope['sustain'], release_time=envelope['release'],
                    peak=1, curve=-4), gate=b['gate'], done_action=0 if owned else 2)
            else:
                env = ugens.EnvGen.ar(envelope=Envelope.percussive(
                    attack_time=envelope["attack"], release_time=envelope["decay"]), done_action=0 if owned else 2)
            output_unit = ugens.OffsetOut if 'granular' in patch or performance_plan is not None else ugens.Out
            if sample_plan is not None or patch.get('granular',{}).get('output_channels',1)==2:
                if sample_plan is not None:
                    from .sample16 import audio_pair
                    signal = audio_pair(signal, ugens)
                stereo = ugens.Balance2.ar(left=signal[0],right=signal[1],position=b['pan'])
                final_signal = stereo*env*b['amplitude']*expression_gain
                if sample_plan is not None:
                    final_signal = audio_pair(final_signal, ugens)
                output_unit.ar(bus=0,source=final_signal)
            else:
                output_unit.ar(bus=0, source=ugens.Pan2.ar(source=signal * env * b["amplitude"] * expression_gain,
                                                       position=b["pan"]))
        definition = b.build(name=("balag_" + digest(patch)[:16] if performance_plan is None
                                   else "balag_perf_" + digest([patch,pitch_capacity])[:16]))
        release = None
        if sample_plan is not None and any('release_sample' in row for row in sample_plan['attacks']):
            from .sample16 import release_definition
            release = release_definition(patch, SynthDefBuilder, ugens)
        writer = None
        if continuous:
            with SynthDefBuilder() as writer_builder:
                for name, bus in control_buses.items():
                    points = control_block_points(continuous[name],CONTROL_BLOCK_SIZE//oversample)
                    value = points[0]['value']
                    if len(points) > 1:
                        value = ugens.EnvGen.kr(envelope=Envelope(
                            amplitudes=[point['value'] for point in points],
                            durations=[(right['frame'] - left['frame']) / project.config['sample_rate']
                                       for left, right in zip(points, points[1:])], curves=['linear']),
                            done_action=0)
                    ugens.ReplaceOut.kr(bus=bus, source=value)
            writer = writer_builder.build(name='balag_controls_' + digest(continuous)[:16])
        from ..circuit17 import processors as circuit_processors
        from ..circuit18 import processors as ladder_processors
        from ..circuit19 import models as voice_circuit_models
        circuit = bool(circuit_processors(patch) or ladder_processors(patch) or voice_circuit_models(patch))
        native_options = {}
        if circuit:
            from ..circuit_runtime import plugin_path
            native_options['ugen_plugins_path'] = plugin_path()
        options = Options(executable=executable("scsynth"), input_bus_channel_count=0,
                          output_bus_channel_count=2, audio_bus_channel_count=64,
                          control_bus_channel_count=128, maximum_node_count=2048,
                          memory_size=8192, threads=1, load_synthdefs=False,
                          zero_configuration=False, verbosity=-1, realtime=False,
                          block_size=CONTROL_BLOCK_SIZE, **native_options)
        score = Score(options=options)
        buffer = None
        table_base = None
        sample_buffers = {}
        with score.at(0):
            score.add_synthdefs(definition, *([writer] if writer is not None else []),
                                *([release] if release is not None else []))
            if table_files:
                tables = [score.add_buffer(file_path=path) for path in table_files]
                table_base = int(tables[0])
                if [int(table) for table in tables] != list(range(table_base,table_base+len(tables))):
                    raise BalagError('Wavetable buffers must be contiguous.')
            from ..instrument_assets import playback_sample
            if sample_plan is not None:
                from ..assets import load_asset
                for asset_id, bound in sample_plan['assets'].items():
                    sample = load_asset(project.root, asset_id)
                    sample_buffers[asset_id] = score.add_buffer(file_path=project.root / sample['path'],
                        channel_indices=[0, 0] if bound['geometry']['channels'] == 1 else [0, 1])
            asset_id = playback_sample(patch) if sample_plan is None else None
            if asset_id is not None:
                from ..assets import load_asset, verify_sample_source
                sample = load_asset(project.root, asset_id)
                if sample["kind"] != "sample":
                    raise BalagError("Only promoted samples may be used in instruments.")
                sample_path = project.root / sample["path"]
                verify_sample_source(project.root, sample_path)
                import soundfile as sf
                info = sf.info(sample_path)
                if info.channels != 1:
                    raise BalagError("Sample playback requires mono; use sample mangle with --operations '[]' first.")
                if 'granular' in patch:
                    from ..granular13 import MAX_SAMPLE_BYTES, MAX_SAMPLE_SECONDS
                    if (sample_path.stat().st_size > MAX_SAMPLE_BYTES or info.frames < 4 or
                            not 1 <= info.samplerate <= 384000 or info.frames/info.samplerate > MAX_SAMPLE_SECONDS):
                        raise BalagError('Granular mono sample exceeds its byte/rate/duration/frame bounds.')
                    buffer = score.add_buffer(file_path=sample_path)
                elif 'excitation' in patch:
                    if not 1 <= info.samplerate <= 384000 or info.frames < 1:
                        raise BalagError('Excitation samples require nonempty audio at no more than384kHz.')
                    seconds = patch['excitation']['seconds']
                    maximum = patch['parameters'][seconds.removeprefix('$param:')]['max'] if isinstance(seconds,str) else seconds
                    buffer = score.add_buffer(file_path=sample_path,
                        frame_count=min(info.frames,math.ceil(maximum*info.samplerate)+2))
                else:
                    buffer = score.add_buffer(file_path=sample_path)
        if writer is not None:
            # Project time zero matches the preroll-cropped output. Run once per track,
            # ahead of all voices, including voices that start later or overlap.
            with score.at(PREROLL):
                score.add_synth(writer)
        choices = {row['attack_id']: row for row in sample_plan['attacks']} if sample_plan is not None else {}
        for event in (project.events() if performance_plan is None else performance_plan.attacks):
            if event.track != track_id:
                continue
            granular_seeds = {}
            if 'granular' in patch:
                from .granular13 import event_seeds
                granular_seeds = event_seeds(event.seed,patch['granular']['seed'])
            onset_seconds = (event.beat * 60 / project.config['tempo'] if performance_plan is None
                             else event.onset_seconds)
            pitch_args = {}
            if pitch_capacity:
                from .performance15 import pitch_arguments
                pitch_args = pitch_arguments(event,pitch_capacity,processing_rate)
            choice, sample_args = choices.get(event.id), {}
            component_args = {}
            if component_variation:
                from .circuit20 import arguments as component_arguments
                component_args = component_arguments(patch,project.config['seed'],event.id)
            selected_buffer = buffer
            if choice is not None:
                from .sample16 import arguments
                sample_args = arguments(choice, sample_plan['assets'])
                selected_buffer = sample_buffers[choice['sample']]
            with score.at(PREROLL + onset_seconds):
                voice = score.add_synth(
                    definition, frequency=event.frequency, amplitude=event.amplitude,
                    pan=event.pan, seed=event.seed, buffer_id=int(selected_buffer) if selected_buffer is not None else 0,
                    **granular_seeds, **pitch_args, **sample_args, **component_args,
                    **({'table_base':table_base} if table_base is not None else {}),
                    **({'add_action': AddAction.ADD_TO_TAIL} if writer is not None else {}),
                    **({'touch': event.touch, 'note_time': onset_seconds} if expressive else {}),
                    **{f'p_{name}': value for name, value in event.parameters.items()})
            if performance_plan is not None:
                for update in event.updates:
                    with score.at(PREROLL + update.seconds):
                        voice.set(amplitude=update.amplitude,touch=update.touch,
                                  **{f'p_{name}':value for name,value in update.parameters.items()})
            if is_adsr:
                gate_end = ((event.beat + event.duration_beats) * 60 / project.config['tempo']
                            if performance_plan is None else event.end_seconds)
                with score.at(PREROLL + gate_end):
                    voice.set(gate=0)
                if choice is not None and 'release_sample' in choice and gate_end < project.duration_seconds:
                    geometry = sample_plan['assets'][choice['release_sample']]['geometry']
                    with score.at(PREROLL + gate_end):
                        score.add_synth(release, buffer_id=int(sample_buffers[choice['release_sample']]),
                            frequency=choice['release_frequency_hz'], root_frequency=sample_args['sample_root_frequency'],
                            amplitude=event.updates[-1].amplitude if event.updates else event.amplitude,
                            pan=event.pan, mono_gain=1 / math.sqrt(2) if geometry['channels'] == 1 else 1,
                            zone_gain=10 ** (choice['release_gain_db'] / 20))
            if owned:
                # Gate-off must precede n_free when stealing at the same instant.
                # The next attack is appended only after both messages.
                with score.at(PREROLL + stops[event.id]):
                    voice.free(force=True)
        duration = (project.duration_seconds if performance_plan is None
                    else performance_plan.duration_seconds)
        with tempfile.TemporaryDirectory(prefix="balag-nrt-") as tmp:
            tmp = Path(tmp)
            osc = tmp / "score.osc"
            with osc.open("wb") as f:
                for datagram in score.iterate_datagrams(until=PREROLL + duration):
                    f.write(struct.pack(">i", len(datagram)))
                    f.write(datagram)
            if performance_evidence is not None:
                import shutil
                evidence = Path(performance_evidence)
                evidence.mkdir(parents=True, exist_ok=False)
                shutil.copyfile(osc, evidence / 'score.osc')
                if sample_plan is not None:
                    import json
                    (evidence / 'sample-selection.json').write_text(json.dumps(sample_plan, indent=2) + '\n')
                (evidence / 'voice.scsyndef').write_bytes(definition.compile())
            raw = tmp / "raw.wav"
            command = options.serialize() + ["-N", str(osc), "_", str(raw),
                       str(processing_rate), "WAV", "float"]
            result = run_audio(command)
            if circuit:
                log = result.stdout + '\n' + result.stderr
                if performance_evidence is not None:
                    (evidence / 'circuit-nrt.log').write_text(log)
                if any(marker in log.lower() for marker in ('balag_circuit_error', 'failure', 'exception', 'not installed')):
                    raise BalagError('Native circuit NRT failed; no output was encoded: ' + log[-1600:])
                if not raw.is_file():
                    raise BalagError('Native circuit NRT produced no raw WAV.')
                # Refuse NaN/Inf before any codec or resampler can conceal it.
                import numpy as np
                import soundfile as sf
                for block in sf.blocks(raw, blocksize=16384, dtype='float32', always_2d=True):
                    if not np.isfinite(block).all():
                        raise BalagError('Native circuit produced nonfinite raw audio; no output was encoded.')
            if not raw.exists() or "FAILURE" in result.stdout or "exception" in result.stdout.lower():
                raise BalagError("scsynth could not render the score: " + result.stdout[-1600:])
            rate = project.config["sample_rate"]
            start, count = round(PREROLL * rate), round(duration * rate)
            filters = (f'aresample={rate}:resampler=soxr:precision=28,' if oversample>1 else '')
            filters += f"atrim=start_sample={start}:end_sample={start+count},asetpts=PTS-STARTPTS"
            run_audio([executable("ffmpeg"), "-v", "error", "-nostdin", "-y", "-threads", "1",
                       "-i", str(raw), "-af", filters,
                       "-c:a", "pcm_f32le", str(output)])
