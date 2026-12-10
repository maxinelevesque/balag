"""Installed master PCM/history gate with genuine saved source/field inputs."""
import argparse
import importlib.abc
import json
import math
import os
from pathlib import Path
import shutil
import struct
import sys
import tempfile
import traceback
import urllib.request
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
PACKAGE = "experiments/spatial-master-v1"


def targets():
    return json.loads((ROOT / PACKAGE / "targets.json").read_text())


def bindings(directory):
    from balag import jobs
    from scripts.processed_field_probe import bindings as source_bindings
    target = targets()
    if "prefix_recovery" in target:
        result = {"prefix-field":jobs._hash_file(Path(directory) / "prefix-field.tar.gz")}
        assert result["prefix-field"] == {k:target["prefix_recovery"]["capsule"][k] for k in ("bytes","sha256")}
    else:
        result = source_bindings(directory)
    actual = jobs._hash_file(Path(directory) / "selected-field.tar.gz")
    assert actual == {k: targets()["prior_field"]["capsule"][k] for k in ("bytes", "sha256")}
    assert sum(v["bytes"] for v in result.values()) + actual["bytes"] <= targets()["maximum_input_capsule_bytes"]
    return {**result, "selected-field": actual}


def prepare(output):
    from balag import jobs
    from scripts.processed_field_probe import prepare as source_prepare
    from scripts.qualification_transport import unpack
    from balag.spatial_field_transport import export_capsule
    if "prefix_recovery" in targets():
        Path(output).mkdir(parents=True,exist_ok=False)
    else:
        source_prepare(output)
    output = Path(output)
    headers = {"Authorization": "token " + os.environ["BALAG_FORGEJO_TOKEN"], "User-Agent": "balag-master-recovery/0.1"}
    roles = ["prefix_recovery","prior_field"] if "prefix_recovery" in targets() else ["prior_field"]
    for role in roles:
        target = targets()[role]
        retained = target["retention"]
        with tempfile.TemporaryDirectory(dir=output.parent) as temporary:
            root = Path(temporary)
            packet = root / "original.zip"
            url = (os.environ["GITHUB_SERVER_URL"] + "/api/v1/repos/" + os.environ["GITHUB_REPOSITORY"] + "/actions/artifacts/") + str(retained["artifact"]["id"]) + "/zip"
            with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=90) as source, packet.open("xb") as sink:
                count = 0
                while block := source.read(1024**2):
                    count += len(block)
                    assert count <= retained["zip_bytes"] <= 64*1024**2
                    sink.write(block)
            assert jobs._hash_file(packet) == {"bytes": retained["zip_bytes"], "sha256": retained["zip_sha256"]}
            wire = root / "return.tar.gz"
            with zipfile.ZipFile(packet) as stored:
                assert stored.getinfo("return.tar.gz").file_size <= 64*1024**2
                with stored.open("return.tar.gz") as source, wire.open("xb") as sink:
                    shutil.copyfileobj(source, sink, 1024**2)
            unpack(wire, root / "returned", retained["source_commit"])
            if role == "prefix_recovery":
                capsule=export_capsule(root / "returned/prefix-field",output / "prefix-field.tar.gz",profile_version=3)
                assert capsule==target["capsule"]
            else:
                shutil.copyfile(root / "returned/selected-field.tar.gz", output / "selected-field.tar.gz")
    bindings(output)


def control(rear):
    values = bytearray()
    for f in range(16384):
        values.extend(struct.pack("<6f", .05*math.sin(2*math.pi*440*f/48000),
            .03*math.sin(2*math.pi*330*f/48000), .02*math.sin(2*math.pi*220*f/48000), 0, 0,
            .8*math.sin(2*math.pi*110*f/48000) if rear and 4096 <= f < 8192 else 0))
    return bytes(values)


def core_pass(raw, profile, binding, *, irregular=False):
    from balag.spatial_master import SpatialMaster
    master = SpatialMaster(profile, binding)
    result, frame, index = bytearray(), 0, 0
    widths = (1, 17, 1023, 4097, 8192) if irregular else (8192,)
    while frame*24 < len(raw):
        end = min(frame+widths[index % len(widths)], len(raw)//24)
        result.extend(master.process_block(raw[frame*24:end*24], first_original_frame=frame))
        frame, index = end, index+1
        if irregular:
            master = SpatialMaster(profile, binding, state=json.loads(json.dumps(master.checkpoint())))
    return bytes(result), master.checkpoint()


def folded(path, matrix):
    """Qualification adapter: actual saved float32 field, exact four-product fold."""
    import numpy as np
    from scripts.verify_processed_source_probe import data_offset
    with Path(path).open("rb") as source:
        source.seek(data_offset(path))
        while raw := source.read(8192*16):
            values = np.frombuffer(raw, dtype="<f4").reshape(-1, 4).astype(np.float64)
            output = np.empty((len(values), 6), dtype="<f4")
            for c, row in enumerate(matrix):
                v = values[:, 0]*row[0]
                for k in range(1, 4):
                    v += values[:, k]*row[k]
                output[:, c] = v
            output[:, 3] = 0
            yield output.tobytes()


def native(output, installed):
    from balag.spatial_binaural import _guard
    _guard()
    import balag
    from balag import jobs, job_transport, spatial_master as master, spatial_processed_field as field
    from balag.spatial_field_stream_render import render_processed
    from balag.spatial_field_stream_export import read_export
    from balag.spatial_field_transport import import_capsule
    from balag.errors import BalagError
    from scripts.processed_field_probe import write, targets as source_targets
    from unittest.mock import patch

    output, installed = Path(output).resolve(), Path(installed).resolve()
    assert Path(balag.__file__).parent == installed / "balag"
    target = targets()
    profile = target["profile"]
    work = output.parent / "master-work"
    work.mkdir()
    mounted = Path(os.environ["BALAG_PROCESSED_FIELD_INPUT"])
    state = {"contract": "spatial-master-native-v1", "source_commit": os.environ["BALAG_SOURCE_COMMIT"],
             "checks": {}, "all_checks_pass": False, "outcome": "started", "scope": target["scope"]}
    write(output / "native-attempt.json", state)
    try:
        assert shutil.disk_usage(work).free >= target["minimum_scratch_free_bytes"]
        bindings(mounted)
        binding = {"source_id": "a"*64, "scene_id": "b"*64, "layout_id": master.layout()["id"],"pose_id":"forward"}
        assert master.layout() == target["layout"]
        for name, rear in (("burst", True), ("baseline", False)):
            raw = control(rear)
            result, final = core_pass(raw, profile, binding)
            (output / (name+"-input.f32")).write_bytes(raw)
            (output / (name+"-master.f32")).write_bytes(result)
            if rear:
                other, other_state = core_pass(raw, profile, binding, irregular=True)
                assert result == other and final == other_state
                state["checks"]["control_arbitrary_blocks_JSON_resume_exact"] = True
        first, last = target["linked_front_measure_frames"]
        def rms(name):
            raw = (output / (name+"-master.f32")).read_bytes()[first*24:last*24]
            return math.sqrt(math.fsum(row[0]**2 for row in struct.iter_unpack("<6f", raw))/(last-first))
        attenuation = 20*math.log10(rms("baseline")/rms("burst"))
        assert attenuation >= target["minimum_linked_front_attenuation_db"]
        state["checks"]["linked_front_attenuation_db"] = attenuation
        rejected = []
        probe = master.SpatialMaster(profile, binding)
        for label, raw, frame in (("nonzero_lfe", struct.pack("<6f",0,0,0,.1,0,0),0),
                ("nonfinite", struct.pack("<6f",float("nan"),0,0,0,0,0),0),
                ("late_zero_state", bytes(24),100000), ("oversized_block",bytes(8193*24),0)):
            before = probe.checkpoint()
            try:
                probe.process_block(raw, first_original_frame=frame)
            except BalagError:
                assert probe.checkpoint() == before
                rejected.append(label)
            else:
                raise AssertionError("Invalid master block accepted: " + label)
        unsafe = master.SpatialMaster({**profile, "drive_db":24, "post_gain_db":12}, binding)
        before = unsafe.checkpoint()
        try:
            unsafe.process_block(struct.pack("<6f",.8,0,0,0,0,0), first_original_frame=0)
        except BalagError:
            assert unsafe.checkpoint() == before
            rejected.append("headroom_rollback")
        else:
            raise AssertionError("Unsafe output accepted")
        state["checks"]["invalid_blocks_and_rollback"] = rejected
        try:
            master.SpatialMaster(profile,{**binding,"pose_id":"translated"},state=probe.checkpoint())
        except BalagError:
            state["checks"]["different_selected_pose_refused"] = True
        else:
            raise AssertionError("Cross-pose checkpoint accepted")
        write(output / "native-attempt.json", state)
        scene = json.loads((ROOT / "experiments/spatial-processed-routing-v1/scene.json").read_text())
        selected = json.loads((ROOT / "experiments/spatial-processed-routing-v1/profile.json").read_text())
        prefix = {**selected, "output_frames": target["actual_prefix_frames"]}
        if "prefix_recovery" in target:
            cap=target["prefix_recovery"]["capsule"]
            import_capsule(mounted / "prefix-field.tar.gz",output / "prefix-field",expected_export_id=cap["export_id"],
                           expected_sha256=cap["sha256"],profile_version=3)
            state["checks"]["field_prefix_recovered_without_rendering"] = True
        else:
            receiver = work / "receiver"
            field.snapshot_receiver(receiver)
            canonical = work / "source"
            source = source_targets()["source_capsules"]["full"]
            job_transport.import_job(mounted / "full-job.tar.gz", canonical, expected_job_id=source["job_id"], expected_sha256=source["sha256"])
            before = jobs.artifacts(canonical)
            with patch("balag.job_worker.execute", side_effect=AssertionError("No source execution")), \
                    patch("balag.render.render", side_effect=AssertionError("No source render")):
                render_processed(canonical, scene, prefix, receiver, output / "prefix-field")
            assert jobs.artifacts(canonical) == before
        saved = target["prior_field"]["capsule"]
        late = work / "late-field"
        import_capsule(mounted / "selected-field.tar.gz", late, expected_export_id=saved["export_id"],
                       expected_sha256=saved["sha256"], profile_version=3)
        prefix_record, prefix_plan = read_export(output / "prefix-field")
        late_record, late_plan = read_export(late)
        assert prefix_plan["scene_id"] == late_plan["scene_id"] and late_plan["profile"]["output_frames"] == [100000,300000]
        assert prefix_plan["profile"]["pose_id"]==late_plan["profile"]["pose_id"]
        matrix = master.layout()["matrix_6_by_acn"]
        bound = {"source_id":prefix_plan["source_id"],"scene_id":prefix_plan["scene_id"],"layout_id":master.layout()["id"],
                 "pose_id":prefix_plan["profile"]["pose_id"]}
        processor = master.SpatialMaster(profile, bound)
        frame = 0
        boundary = target["actual_resume_original_frame"]
        with (output / "actual-input.f32").open("xb") as source_raw, (output / "actual-master.f32").open("xb") as result:
            for raw in folded(output / "prefix-field/field.wav", matrix):
                source_raw.write(raw)
                slices = [raw]
                if frame < boundary < frame+len(raw)//24:
                    n=(boundary-frame)*24
                    slices=[raw[:n],raw[n:]]
                for part in slices:
                    result.write(processor.process_block(part,first_original_frame=frame))
                    frame += len(part)//24
                    if frame == boundary:
                        write(output / "checkpoint.json", processor.checkpoint())
        assert frame == 300000
        final = processor.checkpoint()
        resumed = master.SpatialMaster(profile,bound,state=json.loads((output / "checkpoint.json").read_text()))
        frame = boundary
        with (output / "resumed-master.f32").open("xb") as result, (output / "actual-input.f32").open("rb") as original_input:
            original_input.seek(boundary*24)
            for raw in folded(late / "field.wav",matrix):
                assert original_input.read(len(raw)) == raw
                result.write(resumed.process_block(raw,first_original_frame=frame))
                frame += len(raw)//24
        assert resumed.checkpoint() == final and frame == 300000
        with (output / "actual-master.f32").open("rb") as full, (output / "resumed-master.f32").open("rb") as restored:
            full.seek(boundary*24)
            while raw := restored.read(1024**2):
                assert full.read(len(raw)) == raw
            assert not full.read(1)
        write(output / "final-state.json", final)
        state["checks"]["actual_full_history_saved_late_field_resume_exact"] = True
        state["actual"] = {"prefix_export_id":prefix_record["id"],"late_export_id":late_record["id"],
                           "source_binding":bound,"canonical_source_present":"prefix_recovery" not in target,
                           "source_unchanged":True if "prefix_recovery" not in target else None,"final_state_id":final["id"]}
        if "prefix_recovery" in target:
            for name,expected in target["prefix_recovery"]["prior_master_outputs"].items():
                assert jobs._hash_file(output / name)==expected
            state["checks"]["binding_correction_preserves_all714master_PCM"] = True
        state["loaded_balag_files"] = {n:str(Path(m.__file__).resolve()) for n,m in sys.modules.items() if n.startswith("balag") and getattr(m,"__file__",None)}
        assert all(Path(p).is_relative_to(installed / "balag") for p in state["loaded_balag_files"].values())
        assert sum(p.stat().st_size for p in output.rglob("*") if p.is_file()) < target["maximum_return_expanded_bytes"]
        state.update(all_checks_pass=True,outcome="complete")
    except BaseException:
        state.update(outcome="failed",traceback=traceback.format_exc())
    finally:
        write(output / "native-attempt.json",state)
    return state["all_checks_pass"]


def scalar_oracle(input_path, output_path, profile):
    """Independent direct-form-I recurrence, not product DFII/filter helper."""
    omega=2*math.pi*profile["highpass_hz"]/48000
    c,alpha=math.cos(omega),math.sin(omega)/math.sqrt(2)
    b=[(1+c)/2/(1+alpha),-(1+c)/(1+alpha),(1+c)/2/(1+alpha)]
    a=[1,-2*c/(1+alpha),(1-alpha)/(1+alpha)]
    history=[[0.0]*4 for _ in range(6)]
    attack=math.exp(-1/(profile["attack_seconds"]*48000))
    release=math.exp(-1/(profile["release_seconds"]*48000))
    pre,drive,out=(10**(profile[k]/20) for k in ("pre_gain_db","drive_db","saturation_output_gain_db"))
    out *= 10**(profile["post_gain_db"]/20)
    envelope,maximum,count=0.0,0.0,0
    with Path(input_path).open("rb") as source,Path(output_path).open("rb") as target:
        while raw:=source.read(8192*24):
            actual=target.read(len(raw))
            assert len(actual)==len(raw)
            for frame,observed in zip(struct.iter_unpack("<6f",raw),struct.iter_unpack("<6f",actual)):
                filtered=[0.0]*6
                assert frame[3]==observed[3]==0
                for ch in (0,1,2,4,5):
                    x=frame[ch]*pre
                    x1,x2,y1,y2=history[ch]
                    y=b[0]*x+b[1]*x1+b[2]*x2-a[1]*y1-a[2]*y2
                    history[ch]=[x,x1,y,y1]
                    filtered[ch]=y
                peak=max(abs(x) for x in filtered)
                envelope=peak+(attack if peak>envelope else release)*(envelope-peak)
                over=20*math.log10(max(envelope,1e-8))-profile["threshold_dbfs"]
                slope=1/profile["ratio"]-1
                knee=profile["knee_db"]
                reduction=(slope*(over+knee/2)**2/(2*knee) if knee and -knee/2<over<knee/2 else slope*max(over,0))
                gain=10**(reduction/20)
                expected=[math.tanh(x*gain*drive)*out for x in filtered]
                for x,y in zip(expected,observed):
                    assert math.isfinite(y) and abs(y)<10**(-1/20)
                    maximum=max(maximum,abs(x-y))
                count += 1
        assert not target.read(1)
    return {"frames":count,"maximum_error":maximum}


def verify(directory, commit, output):
    class NoDSP(importlib.abc.MetaPathFinder):
        def find_spec(self,fullname,path=None,target=None):
            if fullname.split(".")[0] in {"numpy","scipy","soundfile","supriya","modal","pyloudnorm"}:
                raise AssertionError("Scalar audit forbids "+fullname)
    sys.meta_path.insert(0,NoDSP())
    from scripts.qualification_transport import unpack
    from scripts.verify_field_public import wheel_files
    from scripts.processed_field_probe import write
    from balag.spatial_master import validate_state
    from balag.spatial_field_stream_export import read_export
    from scripts.verify_processed_source_probe import data_offset
    directory,output=Path(directory),Path(output)
    controller=json.loads((directory / "controller.json").read_text())
    assert controller["returncode"]==0 and len(controller["provider_stops"])==1 and controller["provider_stops"][0]["state"]=="stopped"
    target=targets()
    with tempfile.TemporaryDirectory(dir=output.parent) as folder:
        root=Path(folder) / "returned"
        unpack(directory / "return.tar.gz",root,commit)
        attempt=json.loads((root / "attempt.json").read_text())
        native=json.loads((root / "native-attempt.json").read_text())
        assert attempt["all_checks_pass"] and native["all_checks_pass"] and native["source_commit"]==commit
        members=wheel_files(root,attempt["installed_wheel"],commit)
        measured={name:scalar_oracle(root / (name+"-input.f32"),root / (name+"-master.f32"),target["profile"]) for name in ("burst","baseline","actual")}
        assert measured["burst"]["frames"]==measured["baseline"]["frames"]==target["control_frames"]
        assert measured["actual"]["frames"]==target["actual_prefix_frames"][1]
        assert all(v["maximum_error"]<=target["maximum_scalar_error"] for v in measured.values())
        for name,rear in (("burst",True),("baseline",False)):
            assert (root / (name+"-input.f32")).read_bytes()==control(rear)
        prefix_record,prefix_plan=read_export(root / "prefix-field")
        assert prefix_plan["profile"]["output_frames"]==target["actual_prefix_frames"]
        assert prefix_plan["source_id"]==native["actual"]["source_binding"]["source_id"]
        assert prefix_record["id"]==native["actual"]["prefix_export_id"]
        maximum_fold=0.0
        field_path=root / "prefix-field/field.wav"
        with field_path.open("rb") as field_input,(root / "actual-input.f32").open("rb") as decoded:
            field_input.seek(data_offset(field_path))
            for start in range(0,300000,8192):
                n=min(8192,300000-start)
                fields=field_input.read(n*16)
                raw=decoded.read(n*24)
                assert len(fields)==n*16 and len(raw)==n*24
                for f,actual in zip(struct.iter_unpack("<4f",fields),struct.iter_unpack("<6f",raw)):
                    for ch,weights in enumerate(target["layout"]["matrix_6_by_acn"]):
                        expected=f[0]*weights[0]
                        for k in range(1,4):
                            expected+=f[k]*weights[k]
                        maximum_fold=max(maximum_fold,abs(expected-actual[ch]))
            assert not decoded.read(1)
        assert maximum_fold<=target["maximum_scalar_error"]
        with (root / "actual-master.f32").open("rb") as full,(root / "resumed-master.f32").open("rb") as resumed:
            full.seek(target["actual_resume_original_frame"]*24)
            while raw:=resumed.read(1024**2):
                assert full.read(len(raw))==raw
            assert not full.read(1)
        assert native["checks"]["linked_front_attenuation_db"]>=target["minimum_linked_front_attenuation_db"]
        if "prefix_recovery" in target:
            from balag import jobs
            assert native["checks"]["different_selected_pose_refused"]
            assert native["checks"]["field_prefix_recovered_without_rendering"]
            for name,expected in target["prefix_recovery"]["prior_master_outputs"].items():
                assert jobs._hash_file(root / name)==expected
            assert native["actual"]["source_binding"]["pose_id"]==prefix_plan["profile"]["pose_id"]
        validate_state(json.loads((root / "final-state.json").read_text()),target["profile"],native["actual"]["source_binding"])
    write(output,{"contract":"spatial-master-independent-DFI-audit-v1","source_commit":commit,"all_checks_pass":True,
                  "installed_members":len(members),"oracle":measured,"maximum_field_fold_error":maximum_fold,
                  "native_checks":native["checks"],"scope":target["scope"]})


if __name__ == "__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("command",choices=("prepare","child","native","qualify","verify"))
    p.add_argument("--output",required=True)
    p.add_argument("--installed")
    p.add_argument("--directory")
    p.add_argument("--commit")
    a=p.parse_args()
    if a.command=="native":
        raise SystemExit(0 if native(a.output,a.installed) else 1)
    if a.command=="child":
        from scripts.processed_field_probe import child
        child(a.output,native_script=__file__,gate_contract="spatial-master-wheel-gate-v1")
    elif a.command=="qualify":
        from scripts.processed_field_probe import qualify
        qualify(a.output,a.directory,input_check=bindings,modal_script="scripts/modal_spatial_master_probe.py")
    elif a.command=="verify":
        verify(a.directory,a.commit,a.output)
    else:
        prepare(a.output)
