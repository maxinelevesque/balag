"""Installed mastered-speaker receiver, original-clock FIR and recovery gate."""
import argparse
import importlib.abc
import json
import math
import os
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import tempfile
import traceback
import urllib.request
import zipfile

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
PACKAGE="experiments/spatial-master-receiver-v1"


def targets():
    return json.loads((ROOT/PACKAGE/"targets.json").read_text())


def bindings(directory):
    from balag import jobs
    result={}
    for name,row in targets()["capsules"].items():
        result[name]=jobs._hash_file(Path(directory)/("master-"+name+".tar.gz"))
        assert result[name]=={k:row[k] for k in ("bytes","sha256")}
    assert sum(r["bytes"] for r in result.values())<=targets()["maximum_input_bytes"]
    return result


def prepare(output):
    from balag import jobs
    from scripts.qualification_transport import unpack
    output=Path(output)
    output.mkdir(parents=True,exist_ok=False)
    prior=targets()["prior"]
    headers={"Authorization":"token "+os.environ["BALAG_FORGEJO_TOKEN"],"User-Agent":"balag-master-receiver-recovery/0.1"}
    with tempfile.TemporaryDirectory(dir=output.parent) as temporary:
        root=Path(temporary)
        packet=root/"original.zip"
        url=(os.environ["GITHUB_SERVER_URL"] + "/api/v1/repos/" + os.environ["GITHUB_REPOSITORY"] + "/actions/artifacts/")+str(prior["artifact"]["id"])+"/zip"
        with urllib.request.urlopen(urllib.request.Request(url,headers=headers),timeout=90) as source,packet.open("xb") as sink:
            count=0
            while block:=source.read(1024**2):
                count+=len(block)
                assert count<=prior["zip_bytes"]<=128*1024**2
                sink.write(block)
        assert jobs._hash_file(packet)=={"bytes":prior["zip_bytes"],"sha256":prior["zip_sha256"]}
        wire=root/"return.tar.gz"
        with zipfile.ZipFile(packet) as archive:
            assert archive.getinfo("return.tar.gz").file_size<=128*1024**2
            with archive.open("return.tar.gz") as source,wire.open("xb") as sink:
                shutil.copyfileobj(source,sink,1024**2)
        unpack(wire,root/"returned",prior["source_commit"])
        for name in targets()["capsules"]:
            filename="master-"+name+".tar.gz"
            shutil.copyfile(root/"returned"/filename,output/filename)
    bindings(output)


def moving_profile():
    from balag.spatial_master_receiver import default_profile
    p=default_profile()
    p["id"]="mastered-head-turn"
    keys=[{"frame":f,"orientation_degrees":{"yaw":y,"pitch":0,"roll":0}}
          for f,y in ((0,0),(191999,60),(383999,-20))]
    p["head_orientation"]={"kind":"original_clock_euler_v1","orientation_degrees":keys[0]["orientation_degrees"],"trajectory":keys}
    return p


def pcm(path):
    from scripts.verify_processed_source_probe import data_offset
    raw=Path(path).read_bytes()
    return raw[data_offset(path):]


def scalar_oracle(folder):
    """Direct FIR dot products over actual bytes; no production convolution."""
    folder=Path(folder)
    p=json.loads((folder/"plan.json").read_text())
    filters=json.loads((folder/"filters.json").read_text())
    first,last=p["output_original_frames"]
    speakers=pcm(folder/"master/speakers.wav")
    prefix=(folder/"master/prefix.f32").read_bytes()
    start=first-len(prefix)//24
    source=prefix+speakers
    ears=pcm(folder/"binaural.wav")
    bank=(folder/"kernels.f32").read_bytes()
    rows=filters["controls"]
    quantum=p["control_quantum_frames"]
    controls={r["frame"]:r["kernel_indices"] for r in rows}
    selected=set(range(first,last,targets()["oracle_stride_frames"]))
    selected.update(f for c in (first,last-1,100000) for f in range(c-3,c+4) if first<=f<last)
    maximum=0.0
    gain=10**(p["profile"]["gain_db"]/20)
    for frame in sorted(selected):
        a=min(frame//quantum*quantum,(p["source_frames"]-2)//quantum*quantum)
        b=min(a+quantum,p["source_frames"]-1)
        alpha=(frame-a)/(b-a)
        for ear in (0,1):
            total=0.0
            for column,channel in enumerate((0,1,2,4,5)):
                left,right=controls[a][column],controls[b][column]
                def dot(index):
                    offset=64+(index*2+ear)*558*4
                    return math.fsum(struct.unpack_from("<f",source,(frame-tap-start)*24+channel*4)[0]
                        *struct.unpack_from("<f",bank,offset+tap*4)[0]
                        for tap in range(min(558,frame+1)))
                x=dot(left)
                total+=x if left==right else x+alpha*(dot(right)-x)
            expected=struct.unpack("<f",struct.pack("<f",total*gain))[0]
            actual=struct.unpack_from("<f",ears,(frame-first)*8+ear*4)[0]
            maximum=max(maximum,abs(actual-expected))
    assert maximum<=targets()["maximum_scalar_error"]
    return {"frames_checked":len(selected),"maximum_absolute_error":maximum}


def geometry_oracle(folder):
    """Independent closed-form yaw of the five explicit reference directions."""
    folder=Path(folder)
    p=json.loads((folder/'plan.json').read_text())
    bank=json.loads((folder/'filters.json').read_text())
    moving=p['profile']['head_orientation']['kind']=='original_clock_euler_v1'
    assert p['profile']==(moving_profile() if moving else {
        'schema_version':1,'id':'mastered-headphones','gain_db':0,'head_orientation':{'kind':'authored_master_pose_v1'}})
    maximum=0.0
    for control in bank['controls']:
        frame=control['frame']
        yaw=(60*frame/191999 if frame<=191999 else 60+(frame-191999)*(-80)/192000) if moving else 0
        for angle,index in zip((30,-30,0,110,-110),control['kernel_indices']):
            radians=math.radians(angle-yaw)
            expected=[math.cos(radians),math.sin(radians),0]
            actual=bank['kernels'][index]['query_head_direction_unit']
            maximum=max(maximum,max(abs(a-b) for a,b in zip(actual,expected)))
    assert maximum<=1e-12
    return maximum


def control(output,template):
    """Explicit unsealed internal impulse control, never a master export."""
    from balag import spatial_master_receiver as r,spatial_master_stage as m
    from balag.spatial_master_receiver_render import _ears
    from balag.spatial_field_stream_media import kernel_header
    import numpy as np
    root=output/"impulse-control"
    (root/"master").mkdir(parents=True)
    value={**template,"output_original_frames":[0,4096],"source_frames":4096}
    frames=np.zeros((4096,6),dtype="<f4")
    for c in (0,1,2,4,5):
        frames[32+500*c,c]=.1
    (root/"master/speakers.wav").write_bytes(m.speaker_header(4096)+frames.tobytes())
    (root/"master/prefix.f32").write_bytes(b"")
    rows,directions,_=r.geometry(value)
    assert len(directions)==5
    kernels=np.zeros((5,2,558),dtype="<f4")
    expected=np.zeros((4096,2),dtype="<f4")
    for index,c in enumerate((0,1,2,4,5)):
        kernels[index,0,4+index]=.5
        kernels[index,1,9+index]=.25
        expected[32+500*c+4+index,0]=np.float32(.1)*.5
        expected[32+500*c+9+index,1]=np.float32(.1)*.25
    (root/"kernels.f32").write_bytes(kernel_header(5)+kernels.tobytes())
    tail=_ears(root,value,{"controls":rows})
    error=float(np.max(np.abs(np.frombuffer(pcm(root/"binaural.wav"),dtype="<f4").reshape(-1,2)-expected)))
    assert error<=targets()["maximum_scalar_error"]
    assert tail['kind']=='held-final-filter-discarded-tail' and tail['sample_peak']<=1e-7
    bad=output/'nonzero-final-tail-control'
    (bad/'master').mkdir(parents=True)
    frames[:]=0
    frames[-1,0]=.1
    (bad/'master/speakers.wav').write_bytes(m.speaker_header(4096)+frames.tobytes())
    (bad/'master/prefix.f32').write_bytes(b'')
    shutil.copyfile(root/'kernels.f32',bad/'kernels.f32')
    from balag.errors import BalagError
    try:
        _ears(bad,value,{'controls':rows})
    except BalagError as error_message:
        assert 'final discarded FIR tail exceeds' in str(error_message)
    else:
        raise AssertionError('A nonzero discarded final receiver tail was accepted')
    return {"maximum_absolute_error":error,"silent_final_tail_peak":tail['sample_peak'],
        "nonzero_final_tail_refused":True,"scope":"Unsealed internal sparse-FIR/channel/tail control, not source/master evidence."}


def native(output,installed):
    from balag.spatial_binaural import _guard
    _guard()
    import balag
    import numpy as np
    from balag.cli import parser,dispatch
    from balag.spatial_master_transport import import_capsule
    from balag import spatial_master_receiver as receiver
    from balag.spatial_master_receiver_render import _ears
    from balag.spatial_processed_field import snapshot_receiver
    from scripts.processed_field_probe import write
    from unittest.mock import patch
    output,installed=Path(output).resolve(),Path(installed).resolve()
    assert Path(balag.__file__).parent==installed/"balag"
    work=output.parent/"receiver-work"
    work.mkdir()
    state={"contract":"master-receiver-native-v1","source_commit":os.environ["BALAG_SOURCE_COMMIT"],
           "cases":{},"checks":{},"all_checks_pass":False,"outcome":"started","scope":targets()["scope"]}
    write(output/"native-attempt.json",state)
    try:
        mounted=Path(os.environ["BALAG_PROCESSED_FIELD_INPUT"])
        bindings(mounted)
        for name,row in targets()["capsules"].items():
            import_capsule(mounted/("master-"+name+".tar.gz"),work/name,expected_export_id=row["export_id"],expected_sha256=row["sha256"])
        snapshot=work/"receiver"
        snapshot_receiver(snapshot)
        paths={}
        for mode,profile in (("static",receiver.default_profile()),("moving",moving_profile())):
            profile_file=work/(mode+".json")
            write(profile_file,profile)
            for name in ("whole","first","late"):
                label=mode+"-"+name
                destination=output/label
                args=["spatial","master-receiver-render",str(work/name),"--receiver",str(snapshot),
                      "--profile",str(profile_file),"--output",str(destination),"--json"]
                with patch("balag.job_worker.execute",side_effect=AssertionError("No source render")), \
                     patch("balag.spatial_field_stream_render.render_processed",side_effect=AssertionError("No field render")), \
                     patch("balag.spatial_master_stage_render.render",side_effect=AssertionError("No master render")):
                    result=dispatch(parser().parse_args(args))
                assert result["execution"]=="complete"
                record,value=receiver.read_export(destination)
                state["cases"][label]={"receipt":record,"plan":value,"oracle":scalar_oracle(destination),
                    "geometry_error":geometry_oracle(destination)}
                paths[label]=destination
                write(output/"native-attempt.json",state)
            whole=np.frombuffer(pcm(paths[mode+"-whole"] /"binaural.wav"),dtype="<f4")
            joined=np.concatenate([np.frombuffer(pcm(paths[mode+"-"+n]/"binaural.wav"),dtype="<f4") for n in ("first","late")])
            error=float(np.max(np.abs(whole-joined)))
            assert error<=targets()["maximum_chunk_error"]
            state["checks"][mode+"_whole_vs_joined_maximum_error"]=error
        motion=float(np.max(np.abs(np.frombuffer(pcm(paths["static-whole"]/"binaural.wav"),dtype="<f4")-
                                   np.frombuffer(pcm(paths["moving-whole"]/"binaural.wav"),dtype="<f4"))))
        assert motion>=targets()["minimum_motion_difference"]
        state["checks"]["actual_motion_difference"]=motion
        from balag.errors import BalagError
        try:
            with patch('balag.spatial_master_receiver_render._filters',side_effect=AssertionError('No native filter work on wrong-profile reuse')):
                dispatch(parser().parse_args(['spatial','master-receiver-render',str(work/'whole'),'--receiver',str(snapshot),
                    '--profile',str(work/'moving.json'),'--output',str(paths['static-whole']),'--json']))
        except BalagError as error:
            assert 'another input or head profile' in str(error)
        else:
            raise AssertionError('A completed receiver export accepted another head profile')
        state['checks']['wrong_profile_completed_reuse_refused']=True
        for name in paths:
            if name.endswith("whole"):
                continue
            reference=json.loads((paths[name.split('-')[0]+"-whole"]/"filters.json").read_text())
            local=json.loads((paths[name]/"filters.json").read_text())
            bank=(paths[name]/"kernels.f32").read_bytes()
            reference_bank=(paths[name.split('-')[0]+"-whole"]/"kernels.f32").read_bytes()
            index={tuple(k["query_head_direction_unit"]):i for i,k in enumerate(reference["kernels"])}
            for i,k in enumerate(local["kernels"]):
                j=index[tuple(k["query_head_direction_unit"])]
                assert bank[64+i*4464:64+(i+1)*4464]==reference_bank[64+j*4464:64+(j+1)*4464]
        state["checks"]["matching_original_queries_have_exact_kernel_bytes"]=True
        static_value=state["cases"]["static-whole"]["plan"]
        state["checks"]["sparse_impulse_control"]=control(work,static_value)
        reset=work/"wrong-zero-history"
        (reset/"master").mkdir(parents=True)
        shutil.copyfile(paths["moving-late"]/"master/speakers.wav",reset/"master/speakers.wav")
        (reset/"master/prefix.f32").write_bytes(bytes(557*24))
        shutil.copyfile(paths["moving-late"]/"kernels.f32",reset/"kernels.f32")
        _ears(reset,state["cases"]["moving-late"]["plan"],json.loads((paths["moving-late"]/"filters.json").read_text()))
        difference=float(np.max(np.abs(np.frombuffer(pcm(reset/"binaural.wav")[:557*8],dtype="<f4")-
            np.frombuffer(pcm(paths["moving-late"]/"binaural.wav")[:557*8],dtype="<f4"))))
        assert difference>=targets()["minimum_missing_history_difference"]
        state["checks"]["missing_history_difference"]=difference
        script="""import importlib.abc,sys,json
from pathlib import Path
class Deny(importlib.abc.MetaPathFinder):
 def find_spec(self,fullname,path=None,target=None):
  if fullname.split('.')[0] in {'numpy','scipy','soundfile','supriya','modal'}:raise AssertionError(fullname)
sys.meta_path.insert(0,Deny())
from balag.spatial_master_receiver_render import render
from balag.spatial_master_receiver import file_facts
from balag.jobs import _hash_file
root=Path(sys.argv[1]); before={str(p.relative_to(root)):(p.stat().st_ino,p.stat().st_mtime_ns) for p in root.rglob('*') if p.is_file()}
facts=(file_facts(root),_hash_file(root/'receipt.json'))
r=render(root/'master',root/'receiver',root,profile=json.loads((root/'plan.json').read_text())['profile'])
assert r['execution']=='not_started_complete_export'
assert facts==(file_facts(root),_hash_file(root/'receipt.json'))
assert before=={str(p.relative_to(root)):(p.stat().st_ino,p.stat().st_mtime_ns) for p in root.rglob('*') if p.is_file()}
"""
        for label in ("static-first","moving-late"):
            original=paths[label]
            restored=work/("restored-"+label)
            shutil.copytree(original,restored)
            subprocess.check_output([sys.executable,"-c",script,str(restored)],env={**os.environ,"PYTHONPATH":str(installed)},timeout=90)
            assert receiver.read_export(restored)==receiver.read_export(original)
        state["checks"]["fresh_relocated_noop_without_DSP"]=True
        state["loaded_balag_files"]={n:str(Path(m.__file__).resolve()) for n,m in sys.modules.items() if n.startswith("balag") and getattr(m,"__file__",None)}
        assert all(Path(p).is_relative_to(installed/"balag") for p in state["loaded_balag_files"].values())
        assert sum(p.stat().st_size for p in output.rglob("*") if p.is_file())<=targets()["maximum_return_bytes"]
        state.update(all_checks_pass=True,outcome="complete")
    except BaseException:
        state.update(outcome="failed",traceback=traceback.format_exc())
    finally:
        write(output/"native-attempt.json",state)
    return state["all_checks_pass"]


def verify(directory,commit,output):
    class NoDSP(importlib.abc.MetaPathFinder):
        def find_spec(self,fullname,path=None,target=None):
            if fullname.split('.')[0] in {'numpy','scipy','soundfile','supriya','modal','pyloudnorm','matplotlib'}:
                raise AssertionError(fullname)
    sys.meta_path.insert(0,NoDSP())
    from scripts.qualification_transport import unpack
    from scripts.verify_field_public import wheel_files
    from scripts.processed_field_probe import write
    from balag.spatial_master_receiver import read_export
    directory,output=Path(directory),Path(output)
    controller=json.loads((directory/"controller.json").read_text())
    assert controller["returncode"]==0 and len(controller["provider_stops"])==1 and controller["provider_stops"][0]["state"]=="stopped"
    with tempfile.TemporaryDirectory(dir=output.parent) as temporary:
        root=Path(temporary)/"returned"
        unpack(directory/"return.tar.gz",root,commit)
        attempt=json.loads((root/"attempt.json").read_text())
        native=json.loads((root/"native-attempt.json").read_text())
        assert attempt["all_checks_pass"] and native["all_checks_pass"] and native["source_commit"]==commit
        members=wheel_files(root,attempt["installed_wheel"],commit)
        audits={}
        for name,case in native["cases"].items():
            record,value=read_export(root/name)
            assert record==case["receipt"] and value==case["plan"]
            assert value["master_export_id"]==targets()["capsules"][name.split('-')[1]]["export_id"]
            audits[name]=scalar_oracle(root/name)
            assert audits[name]==case["oracle"]
            assert geometry_oracle(root/name)==case['geometry_error']
        for mode in ('static','moving'):
            whole=pcm(root/(mode+'-whole')/'binaural.wav')
            joined=b''.join(pcm(root/(mode+'-'+n)/'binaural.wav') for n in ('first','late'))
            error=max(abs(x[0]-y[0]) for x,y in zip(struct.iter_unpack('<f',whole),struct.iter_unpack('<f',joined)))
            assert len(whole)==len(joined) and error==native['checks'][mode+'_whole_vs_joined_maximum_error']<=targets()['maximum_chunk_error']
        assert native['checks']['fresh_relocated_noop_without_DSP']
    assert not {'numpy','scipy','soundfile','supriya','modal'} & sys.modules.keys()
    write(output,{'contract':'master-receiver-independent-scalar-audit-v1','source_commit':commit,'all_checks_pass':True,
        'installed_members':len(members),'audits':audits,'native_checks':native['checks'],'scope':targets()['scope']})


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('command',choices=('prepare','child','native','qualify','verify'))
    p.add_argument('--output',required=True)
    p.add_argument('--directory')
    p.add_argument('--installed')
    p.add_argument('--commit')
    a=p.parse_args()
    if a.command=='native':
        raise SystemExit(0 if native(a.output,a.installed) else 1)
    elif a.command=='child':
        from scripts.processed_field_probe import child
        child(a.output,native_script=__file__,gate_contract='master-receiver-wheel-gate-v1')
    elif a.command=='qualify':
        from scripts.processed_field_probe import qualify
        qualify(a.output,a.directory,input_check=bindings,modal_script='scripts/modal_spatial_master_receiver_probe.py')
    elif a.command=='verify':
        verify(a.directory,a.commit,a.output)
    else:
        prepare(a.output)
