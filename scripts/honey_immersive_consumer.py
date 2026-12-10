"""Continuous saved7.1.4master consumers; no second master."""

from contextlib import nullcontext
import hashlib
import json
import math
import os
from pathlib import Path
import tempfile
import wave
import zipfile


def stereo_audition(raw6, output, *, frames):
    """Compact stereo proxy of the saved speaker fold, not binaural rendering."""
    from balag.spatial_binaural import _guard
    _guard()
    import subprocess
    import numpy as np
    from scripts.honey_review_consumer import meter, run

    raw6, output = Path(raw6), Path(output)
    if (type(frames) is not int or not 0 < frames <= 48000*480
            or raw6.stat().st_size != frames*24 or output.exists() or output.is_symlink()):
        raise ValueError('Stereo audition requires a new output and complete bounded six-channel PCM.')
    pan = ('pan=stereo|c0=c0+0.7071067811865476*c2+0.7071067811865476*c4'
           '|c1=c1+0.7071067811865476*c2+0.7071067811865476*c5')
    with tempfile.TemporaryDirectory(dir=output.parent) as folder:
        root = Path(folder)
        raw = root/'stereo.f32'
        run(['-n','-f','f32le','-ar','48000','-ac','6','-channel_layout','5.1(side)',
             '-i',raw6,'-af',pan,'-c:a','pcm_f32le','-f','f32le',raw])
        if raw.stat().st_size != frames*8:
            raise ValueError('Stereo fold changed the original sample clock.')
        measured = meter(raw,2)
        if not all(math.isfinite(v) for v in measured.values()):
            raise ValueError('Stereo fold must have finite non-silent meter results.')
        target = min(-20.,measured['lufs']-1.3-measured['dbtp']-1)
        for _ in range(3):
            gain = target-measured['lufs']
            run(['-y','-f','f32le','-ar','48000','-ac','2','-channel_layout','stereo',
                 '-i',raw,'-af',f'volume={gain}dB','-c:a','libmp3lame','-b:a','320k',
                 '-map_metadata','-1',output])
            decoded = meter(output)
            if decoded['dbtp'] < -1.2:
                break
            target -= decoded['dbtp']+1.4
        if not all(math.isfinite(v) for v in decoded.values()) or decoded['dbtp'] >= -1:
            raise ValueError('Decoded stereo audition exceeds its peak ceiling.')
        probe = subprocess.run(['ffprobe','-v','error','-show_entries',
            'stream=codec_name,sample_rate,channels','-of','json',str(output)],
            check=True,capture_output=True,text=True,timeout=60)
        if json.loads(probe.stdout)['streams'] != [{'codec_name':'mp3','sample_rate':'48000','channels':2}]:
            raise ValueError('Stereo audition has unexpected codec/channel geometry.')
        decoded_path = root/'decoded.f32'
        run(['-n','-i',output,'-map','0:a:0','-vn','-c:a','pcm_f32le','-f','f32le',decoded_path])
        if decoded_path.stat().st_size != frames*8:
            raise ValueError('Gapless MP3 decoding changed the selected sample count.')
        energy = np.zeros(2)
        with decoded_path.open('rb') as stream:
            while block := stream.read(8192*8):
                samples = np.frombuffer(block,dtype='<f4').reshape(-1,2)
                if not np.isfinite(samples).all():
                    raise ValueError('Decoded stereo audition contains nonfinite PCM.')
                energy += np.sum(samples.astype(np.float64)**2,axis=0)
        if not all(energy > 0):
            raise ValueError('Decoded stereo audition has an empty channel.')
    with output.open('rb') as stream:
        sha = hashlib.file_digest(stream,'sha256').hexdigest()
    return {'file':output.name,'bytes':output.stat().st_size,'sha256':sha,
            'frames':frames,'sample_rate':48000,'channels':2,'gain_db':gain,
            'input':measured,'decoded':decoded,'target_lufs':-20.,'decoded_channel_energy':energy.tolist(),
            'downmix':{'L':{'FL':1.,'FC':math.sqrt(.5),'SL':math.sqrt(.5)},
                       'R':{'FR':1.,'FC':math.sqrt(.5),'SR':math.sqrt(.5)},'LFE':0.},
            'scope':'One declared stereo downmix and scalar delivery gain from the saved5.1fold; no second master, source-stereo or binaural claim.'}


def encode_programme(root, archive, *, expected_id):
    """Encode authenticated saved PCM directly; no synthesis/session restoration."""
    return encode(root, archive, None, programme_id=expected_id)


def encode(root, archive, checks, *, programme_id=None):
    from balag.spatial_binaural import _guard
    _guard()
    import numpy as np
    import soundfile as sf
    from balag import spatial_master_stage as master, processed_validation
    from balag.spatial_processed_session import _read
    from balag.spatial_review_policy import IMMERSIVE_REVIEW_INTENTS, HONEY_IMMERSIVE_EVIDENCE_BYTES, TRILOGY_DEMO_FULL_INTENTS, immersive_levels, immersive_clock, surround_filename
    from balag.spatial_processed_sequence import SURROUND_CONSUMER
    from balag.spatial_surround import fold_matrix
    from scripts.honey_review_consumer import meter, run
    root, archive = Path(root), Path(archive)
    programme = None
    if programme_id is None:
        config = json.loads((root / "session.json").read_text())
        _, config, intent, progress = _read(root, config["id"])
        assert checks["pass"]
    else:
        from balag.master_programme import read
        programme = read(root, expected_id=programme_id)
        config = {"id":programme["session_id"]}
        # Consumer view of an independently authenticated programme, not a
        # fabricated source session or a persisted verified flag.
        intent = {"id":programme["intent_id"], "source_id":programme["source_id"],
                  "scene_id":programme["scene_id"], "master_profile":programme["profile"],
                  "audition_original_frames":programme["selection"],
                  "consumer_profile":SURROUND_CONSUMER,
                  "chunks":[{"index":i} for i in range(len(programme["chunks"]))]}
        progress = None
    assert intent["id"] in IMMERSIVE_REVIEW_INTENTS
    clock = immersive_clock(intent["id"])
    assert tuple(intent["audition_original_frames"]) == clock
    assert intent["master_profile"]["schema_version"] == 2
    levels = immersive_levels(intent["id"])
    start, end = clock
    surround_only = intent.get('consumer_profile') == SURROUND_CONSUMER
    frames = end-start
    report = {"source_commit":os.environ["BALAG_SOURCE_COMMIT"], "intent_id":intent["id"],
              "session_id":config["id"], "source_id":intent["source_id"],
              "original_frames":[start,end], "frames":frames, "sample_rate":48000,
              "channels":["FL","FR","FC","LFE","SL","SR","RL","RR","TFL","TFR","TRL","TRR"],
              "master":"one eleven-main linked nonlinear7.1.4master from original zero",
              "fold":"one declared601fold of saved final7.1.4PCM for the comparison only",
              "chunks":[], "renditions":{}, "native_checks":checks}
    if programme is not None:
        report['programme_id'] = programme_id
        report['dsp_execution'] = 'not_started_saved_master_only'
    with tempfile.TemporaryDirectory(dir=archive.parent) as temporary, processed_validation.scope():
        temp = Path(temporary)
        raw12, raw6 = temp / "immersive.f32", temp / "surround.f32"
        peaks, energy = np.zeros(12), np.zeros(12)
        matrix = np.asarray(fold_matrix(), dtype=np.float64)
        cursor, previous, written = 0, None, 0
        with (nullcontext(None) if surround_only else raw12.open("xb")) as immersive, raw6.open("xb") as surround:
            for row in intent["chunks"]:
                index = row["index"]
                path = root / f"chunks/{index}/master"
                compiled_chunk = programme is not None and programme["contract"] == "master-programme-v2"
                if compiled_chunk:
                    saved = programme["chunks"][index]
                    record = saved["producer"]
                    audio_path = root / saved["file"]
                    a, b = record["frames"]
                    assert a == cursor and record["binding"]["source_id"] == intent["source_id"]
                    assert record["binding"]["scene_id"] == intent["scene_id"]
                    assert record["predecessor_id"] == (previous["id"] if previous else None)
                    if previous:
                        assert record["state_in"] == previous["state_out"]
                    chunk = {"index": index, "original_frames": [a, b],
                        "master_block_id": record["id"], "field_content_sha256": record["field"]["sha256"],
                        "state_in_id": record["state_in"]["id"], "state_out_id": record["state_out"]["id"],
                        "source_chain_id": record["chain_id"]}
                elif programme is None:
                    record, plan = master.read_export(path)
                    assert record["id"] == progress["packets"][f"master-{index}"]["artifact"]["artifact_id"]
                    assert plan["field_export_id"] == progress["packets"][f"field-{index}"]["artifact"]["artifact_id"]
                    audio_path = path / "speakers.wav"
                else:
                    saved = programme['chunks'][index]
                    record, plan = saved['receipt'], saved['plan']
                    audio_path = root / saved['file']
                if not compiled_chunk:
                    a,b = plan["output_original_frames"]
                    assert a == cursor and plan["profile"] == intent["master_profile"]
                    assert plan["source_binding"]["source_id"] == intent["source_id"]
                    assert plan["source_binding"]["scene_id"] == intent["scene_id"]
                    assert plan["predecessor_id"] == (previous["id"] if previous else None)
                    if previous:
                        assert record["state_in_id"] == previous["state_out_id"]
                        assert record["files"]["prefix.f32"] == previous["files"]["tail.f32"]
                    chunk = {"index":index,"original_frames":[a,b],
                        "master_export_id":record["id"], "field_export_id":plan["field_export_id"],
                        "state_in_id":record["state_in_id"],"state_out_id":record["state_out_id"],
                        "source_chain_id":plan["source_chain_id"]}
                previous, cursor = record, b
                low, high = max(a,start), min(b,end)
                report["chunks"].append(chunk)
                if low >= high:
                    continue
                with sf.SoundFile(audio_path) as audio:
                    assert (audio.frames,audio.channels,audio.samplerate) == (b-a,12,48000)
                    audio.seek(low-a)
                    left = high-low
                    while left:
                        data = audio.read(min(left,8192), dtype="float32", always_2d=True)
                        assert len(data) and np.isfinite(data).all() and np.all(data[:,3] == 0)
                        peaks = np.maximum(peaks,np.max(np.abs(data),axis=0))
                        energy += np.sum(data.astype("float64")**2,axis=0)
                        if immersive is not None:
                            immersive.write(data.astype("<f4").tobytes())
                        folded = np.zeros((len(data),6),dtype=np.float64)
                        for c in range(12):
                            folded += data[:,c,None].astype(np.float64)*matrix[None,:,c]
                        surround.write(folded.astype("<f4").tobytes())
                        written += len(data)
                        left -= len(data)
                print("HONEY_IMMERSIVE_CONSUMER_CHUNK="+str(index),flush=True)
        assert cursor == end and written == frames and peaks[3] == 0
        assert all(energy[c] > 0 for c in range(12) if c != 3)
        if not surround_only:
            gain_db = min(16.0, -3-20*math.log10(max(peaks)))
            gain = 10**(gain_db/20)
            cbi = temp / "cbi16.wav"
            mapping = [0,1,2,3,4,5,6,7,None,None,8,9,None,None,10,11]
            quantization_error = 0.
            with raw12.open("rb") as source, wave.open(str(cbi),"wb") as target:
                target.setparams((16,3,48000,frames,"NONE","not compressed"))
                while block := source.read(8192*48):
                    data = np.frombuffer(block,dtype="<f4").reshape(-1,12).astype(np.float64)*gain
                    assert np.max(np.abs(data)) < 1
                    samples = np.rint(data*(2**23-1)).astype("<i4")
                    quantization_error = max(quantization_error,float(np.max(np.abs(samples.astype(np.float64)/(2**23-1)-data))))
                    output = np.zeros((len(data),16,3),dtype=np.uint8)
                    octets = samples.view(np.uint8).reshape(-1,12,4)
                    for channel, source_channel in enumerate(mapping):
                        if source_channel is not None:
                            output[:,channel,:] = octets[:,source_channel,:3]
                    target.writeframesraw(output.tobytes())
            assert quantization_error <= .50001/(2**23-1)
            report.update(channel_peaks=peaks.tolist(), channel_energy=energy.tolist(),
                pcm24_gain_db=gain_db, maximum_quantization_error=quantization_error,
                cbi16={"file":cbi.name,"bytes":cbi.stat().st_size,
                       "sha256":hashlib.sha256(cbi.read_bytes()).hexdigest(),"mapping_from_master":mapping})
        else:
            report['consumer_profile'] = SURROUND_CONSUMER
            report['delivery_policy'] = levels
            report.update(channel_peaks=peaks.tolist(),channel_energy=energy.tolist())
        measured = meter(raw6,6)
        target_lufs = min(levels['raw_target_lufs'], measured["lufs"]-1.3-measured["dbtp"]-1)
        output = temp / surround_filename(intent['id'],streamed=surround_only)
        for _ in range(3):
            level = target_lufs-measured["lufs"]
            run(["-y","-f","f32le","-ar","48000","-ac","6","-channel_layout","5.1(side)","-i",raw6,
                "-f","lavfi","-i","color=c=0x182a38:s=320x180:r=10","-map","1:v:0","-map","0:a:0",
                "-t",format(frames/48000,".12f"),"-c:v","libx264","-preset","ultrafast","-threads:v","1",
                "-pix_fmt","yuv420p","-af",f"volume={level}dB","-c:a","eac3","-b:a","640k",
                "-dialnorm",str(levels['dialnorm_dbfs']),"-map_metadata","-1","-movflags","+faststart",output])
            decoded = meter(output)
            if decoded["dbtp"] < -1.2:
                break
            target_lufs -= decoded["dbtp"]+1.4
        assert decoded["dbtp"] < -1
        report["renditions"]["surround"] = {"file":output.name,"gain_db":level,
            "decoded":decoded,"sha256":hashlib.sha256(output.read_bytes()).hexdigest(),"bytes":output.stat().st_size}
        if levels['metadata_target_lufs'] is not None:
            from scripts.coded_meter import meter as coded_meter
            normalized = coded_meter(output,atmos=True,target_level=-31)
            if (abs(decoded['lufs']-levels['raw_target_lufs']) > .3
                    or abs(normalized['lufs']-levels['metadata_target_lufs']) > .3 or normalized['dbtp'] >= -1):
                raise ValueError('Surround comparison levels failed: '+json.dumps(
                    {'raw':decoded,'metadata_applied':normalized,'targets':levels},allow_nan=False))
            report['renditions']['surround']['metadata_applied_levels'] = normalized
            report['comparison_policy'] = levels
        report["scope"] = "Actual source-bound original-zero7.1.4master, CBI16PCM and5.1fold comparison. Official Atmos encoding, independent object decode, device playback and final comparison matching remain separate."
        if surround_only:
            report['scope'] = 'Continuous source-bound selected programme, one601fold of saved7.1.4master PCM. Only5.1MP4 and technical report returned; no CBI16export, Atmos encode, second master or listening acceptance.'
        auditions = []
        if intent['id'] in TRILOGY_DEMO_FULL_INTENTS:
            stereo = temp/(output.stem.removesuffix('-surround')+'-stereo.mp3')
            report['renditions']['stereo'] = stereo_audition(raw6,stereo,frames=frames)
            auditions.append(stereo)
            report['scope'] = 'Continuous saved7.1.4programme to5.1MP4 and a declared stereo-fold MP3 audition; no second master, binaural rendering, Atmos encode or listening acceptance.'
        (temp / "technical.json").write_text(json.dumps(report,indent=2)+"\n")
        with zipfile.ZipFile(archive,"x",compression=zipfile.ZIP_STORED) as bundle:
            for path in ((output,*auditions,temp / "technical.json") if surround_only else (cbi,output,*auditions,temp / "technical.json")):
                bundle.write(path,path.name)
    if programme is not None:
        # Detect changed inputs over the consumer operation without replaying
        # source/field/master semantics or restoring their original workspaces.
        read(root, expected_id=programme_id)
    assert archive.stat().st_size <= HONEY_IMMERSIVE_EVIDENCE_BYTES
    return {"bytes":archive.stat().st_size,"sha256":hashlib.sha256(archive.read_bytes()).hexdigest()}
