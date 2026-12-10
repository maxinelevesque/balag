"""Extend a validated sequence prefix without invalidating its source producer.

Long intents use the sequence contract's existing1MiBmetadata bound, independently
of an ordinary job's256KiBbound. The original planner/producer bytes remain pinned.
No audio, source-family relaxation, enlarged component caps or provider dispatch.
"""

from copy import deepcopy
import hashlib
import json
from pathlib import Path
import shutil
import tempfile

from . import jobs, processed_source, spatial_processed_sequence as sequence
from .authoring import _directory, _publish_new
from .bounded_io import read_regular
from .errors import BalagError
from .project import digest, load

CONTRACT = 'spatial-processed-prefix-extension-v1'


def encoded(value):
    raw = (json.dumps(value,sort_keys=True,separators=(',',':'),allow_nan=False)+'\n').encode()
    if len(raw) > sequence.MAX_METADATA:
        raise BalagError('Extended sequence exceeds the existing1MiBintent metadata bound.')
    return raw


def extend(basis, source_jobs, *, bars, max_bytes=sequence.MAX_METADATA):
    encoded(basis)
    jobs._unseal(basis,'id')
    sequence.summary(basis)
    if ('extension' in basis or basis['implementation'] != sequence.implementation()
            or basis['contract'] not in (sequence.IMMERSIVE_CONTRACT,sequence.SURROUND_CONTRACT)
            or not isinstance(source_jobs,(list,tuple)) or not 1 <= len(source_jobs) <= sequence.MAX_SOURCES
            or type(max_bytes) is not int or not 1024 <= max_bytes <= sequence.MAX_METADATA):
        raise BalagError('Extension requires a pinned original immersive prefix and bounded source jobs.')
    windows,common,project = [],None,None
    for directory in source_jobs:
        with jobs._locked(directory) as root:
            request=jobs._request(root)
            candidate=sequence._same_source(request)
            if 'spatial' in request or common is not None and candidate != common:
                raise BalagError('Extended windows differ in source/native/assets/renderer or gain policy.')
            common=candidate
            selected_project=load(root/'source')
            windows.append(processed_source._plan(root,request,selected_project))
            if project is None:
                project=selected_project
    windows.sort(key=lambda row:(row['clock']['selected_original_frames'],row['job_id']))
    by_id={w['job_id']:w for w in windows}
    if len(by_id) != len(windows) or any(by_id.get(w['job_id']) != w for w in basis['source_windows']):
        raise BalagError('Extension must retain every exact unique prefix source window.')
    scene=sequence._scene(basis['scene'])
    profile=sequence.spatial_master.normalize(basis['master_profile'])
    history=round(project.duration_seconds*48000)
    if (basis['source_id'] != project.identity or basis['scene_id'] != digest(scene)
            or basis['master_profile_id'] != digest(profile)
            or basis['source_renderer_identity'] != common['implementation']['identity']
            or basis['source_history_frames'] != [0,history]):
        raise BalagError('Prefix source/scene/master/history binding differs from actual windows.')
    selected=sequence._bounds(project,bars)
    audition=list(project.frame_bounds(*selected))
    checkpoint=basis['profile']['checkpoint_frames']
    end=basis['processing_original_frames'][1]
    if (basis['processing_original_frames'] != [0,basis['audition_original_frames'][1]]
            or end % checkpoint or audition[1] <= end):
        raise BalagError('Extension needs a strictly longer selection and a complete prefix checkpoint.')
    intent_profile=sequence.sequence_profile(0,audition[1],basis['profile']['pose_id'],checkpoint_frames=checkpoint)
    spans=sequence.intervals(intent_profile)
    if len(spans) > sequence.MAX_CHUNKS:
        raise BalagError('Extension exceeds the unchanged chunk count bound.')
    chunks=[]
    for index,span in enumerate(spans):
        child_profile=sequence.chunk_profile(*span,basis['profile']['pose_id'])
        output_controls=sequence.control_intervals(scene,first_frame=span[0],last_frame=span[1])
        support=[max(0,output_controls[0]['work_frames'][0]-sequence.KERNEL_FRAMES+1),output_controls[-1]['work_frames'][1]]
        controls=sequence.control_intervals(scene,first_frame=support[0],last_frame=support[1])
        reads=[controls[0]['work_frames'][0],controls[-1]['work_frames'][1]]
        window=next((w for w in windows if w['clock']['selected_original_frames'][0] <= reads[0]
                     and reads[1] <= w['clock']['selected_original_frames'][1]),None)
        if window is None:
            raise BalagError('No single extended source window covers complete control/FIR support.')
        clock,work=sequence._bind(window,scene,child_profile)
        if clock['source_read_original_frames'] != reads:
            raise BalagError('Extended support changed during source binding.')
        maximum=work['budget']['maximum_derivative_bytes']+sequence.MASTER_CHUNK_BYTES
        if maximum > sequence.BATCH_BYTES:
            raise BalagError('Extended child exceeds the unchanged512MiBbatch budget.')
        chunk={'index':index,'key':'frames-'+str(span[0])+'-'+str(span[1]),
            'source_job_id':window['job_id'],'source_plan_id':window['id'],'profile':child_profile,
            'clock':clock,'work':work,'master_predecessor_index':None if index == 0 else index-1,
            'audition_original_frames':[max(span[0],audition[0]),min(span[1],audition[1])]
                if max(span[0],audition[0]) < min(span[1],audition[1]) else None,
            'maximum_retained_component_bytes':maximum}
        if index < len(basis['chunks']):
            before={**basis['chunks'][index],'audition_original_frames':chunk['audition_original_frames']}
            if chunk != before:
                raise BalagError('Extension changes an original prefix source/field/master work item.')
        chunks.append(chunk)
    if len(basis['chunks']) != end//checkpoint:
        raise BalagError('Prefix chunk inventory differs from its complete checkpoint clock.')
    batches=[]
    for row in chunks:
        size=row['maximum_retained_component_bytes']
        if not batches or batches[-1]['maximum_bytes']+size > sequence.BATCH_BYTES:
            batches.append({'index':len(batches),'chunk_indices':[],'maximum_bytes':0})
        batches[-1]['chunk_indices'].append(row['index'])
        batches[-1]['maximum_bytes']+=size
    source_bytes=sum(w['budget']['maximum_selected_return_bytes'] for w in windows)
    component_bytes=sum(c['maximum_retained_component_bytes'] for c in chunks)
    consumer_bytes=sequence.consumer_bytes(audition[1]-audition[0],immersive=True,
        surround_only=basis['contract']==sequence.SURROUND_CONTRACT)
    total=source_bytes+component_bytes+consumer_bytes
    if consumer_bytes > sequence.BATCH_BYTES or total > sequence.MAX_STAGE_BYTES:
        raise BalagError('Extension exceeds unchanged consumer or retained-stage byte bounds.')
    implementation={'original_planner':sequence.implementation(),
        'extension_sha256':hashlib.sha256(read_regular(Path(__file__),2*1024**2)).hexdigest()}
    implementation['id']=digest(implementation)
    value=deepcopy(basis)
    value.update(implementation=implementation,profile=intent_profile,selected_bars=selected,
        audition_original_frames=audition,processing_original_frames=[0,audition[1]],source_windows=windows,
        chunks=chunks,batches=batches,budget={'source_returns_maximum_bytes':source_bytes,
            'components_maximum_bytes':component_bytes,'consumer_maximum_bytes':consumer_bytes,
            'retained_stage_maximum_bytes':total,'retained_stage_limit_bytes':sequence.MAX_STAGE_BYTES,
            'batch_limit_bytes':sequence.BATCH_BYTES,
            'minimum_scratch_free_bytes':sequence.RAW_CACHE_BYTES+total+sequence.SCRATCH_RESERVE},
        extension={'contract':CONTRACT,'basis':deepcopy(basis)})
    value.pop('id')
    value=jobs._seal(value,'id')
    if len(encoded(value)) > max_bytes:
        raise BalagError('Extended sequence exceeds the requested metadata budget.')
    return value


def reproduce(intent, source_jobs):
    extension=intent.get('extension')
    if not isinstance(extension,dict) or set(extension) != {'contract','basis'} or extension['contract'] != CONTRACT:
        raise BalagError('Unknown processed prefix extension.')
    return extend(extension['basis'],source_jobs,bars='-'.join(map(str,intent['selected_bars'])))


def save(value, output, *, max_bytes=12000):
    extension=value.get('extension',{})
    if set(extension) != {'contract','basis'} or extension['contract'] != CONTRACT:
        raise BalagError('Unknown processed prefix extension.')
    summary=sequence.summary(value,max_bytes=max_bytes)
    raw=encoded(value)
    output=Path(output).absolute()
    if output.exists() or output.is_symlink():
        return sequence.inspect(output,expected_id=value['id'],max_bytes=max_bytes)
    output.parent.mkdir(parents=True,exist_ok=True)
    _directory(output.parent)
    stage=Path(tempfile.mkdtemp(prefix='.extended-sequence-',dir=output.parent))
    try:
        (stage/'intent.json').write_bytes(raw)
        (stage/'summary.json').write_bytes(jobs._json(sequence.summary(value)))
        _publish_new(stage,output)
    finally:
        if stage.exists():
            shutil.rmtree(stage)
    return summary
