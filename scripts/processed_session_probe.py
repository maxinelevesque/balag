"""Installed serial session, real interrupted stages and packet-only recovery."""
import argparse
import hashlib
import importlib.abc
import json
import os
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import tempfile
import traceback
from unittest.mock import patch

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
PACKAGE="experiments/spatial-processed-session-v1"


def targets():
    return json.loads((ROOT/PACKAGE/"targets.json").read_text())


def write(path,value):
    Path(path).write_text(json.dumps(value,indent=2,allow_nan=False)+"\n")


def bindings(directory):
    from balag import jobs
    t=targets()
    actual={name:jobs._hash_file(Path(directory)/(name+"-job.tar.gz")) for name in t["inputs"]}
    assert actual=={n:{k:r[k] for k in ("bytes","sha256")} for n,r in t["inputs"].items()}
    assert sum(r["bytes"] for r in actual.values())<=t["maximum_input_bytes"]
    return actual


def prepare(output):
    from scripts.processed_field_probe import prepare as recover703
    recover703(output)
    bindings(output)


def intent(job):
    from balag import spatial_processed_sequence as sequence
    scene=json.loads((ROOT/"experiments/spatial-processed-routing-v1/scene.json").read_text())
    scene["schema_version"]=8
    return sequence.plan([job],scene,bars="1-2",checkpoint_frames=96000)


def facts(root):
    from balag import jobs
    from balag.bounded_io import read_regular
    result={}
    for p in root.rglob("*"):
        if not p.is_file():
            continue
        if p.stat().st_size==0:
            assert read_regular(p,1)==b""
            row={"bytes":0,"sha256":hashlib.sha256(b"").hexdigest()}
        else:
            row=jobs._hash_file(p)
        result[p.relative_to(root).as_posix()]={**row,"inode":p.stat().st_ino,"mtime_ns":p.stat().st_mtime_ns}
    return result


def compare(root,whole):
    from scripts.spatial_master_receiver_probe import pcm,scalar_oracle,geometry_oracle
    t=targets()
    result={}
    for name,component in (("field","input-field.wav"),("speakers","speakers.wav"),("ears","binaural.wav")):
        original=pcm(whole/component if name=="ears" else whole/"master"/component)
        joined=b"".join(pcm(root/"chunks"/str(i)/("field/field.wav" if name=="field" else
            "master/speakers.wav" if name=="speakers" else "receiver/binaural.wav")) for i in range(2))
        assert len(original)==len(joined)
        error=max(abs(a[0]-b[0]) for a,b in zip(struct.iter_unpack("<f",original),struct.iter_unpack("<f",joined)))
        if name!="ears":
            assert original==joined
        assert error<=t["maximum_ear_error"]
        result[name]={"frames":192000,"all_PCM_bytes_equal":original==joined,"maximum_absolute_error":error}
    assert (whole/"master/state-out.json").read_bytes()==(root/"chunks/1/master/state-out.json").read_bytes()
    result["final_master_state_bytes_equal"]=True
    result["receiver_oracles"]={name:{"scalar":scalar_oracle(folder),"geometry_error":geometry_oracle(folder)}
        for name,folder in (("whole",whole),("first",root/"chunks/0/receiver"),("late",root/"chunks/1/receiver"))}
    return result


def recover(snapshot,output):
    """Public packet-only recovery; also used in a fresh DSP-denied process."""
    from balag import spatial_processed_session as session
    from balag.bounded_io import read_json
    saved=read_json(snapshot/"session.json",1024**2)
    planned=read_json(snapshot/"intent/intent.json",1024**2)
    state=read_json(snapshot/"progress.json",1024**2)
    created=session.create(snapshot/"intent",snapshot/"receiver",output,expected_intent_id=planned["id"],
                           receiver_profile=saved["receiver_profile"])
    assert created["session_id"]==saved["id"]
    for key,_,_ in session._specs(planned):
        if key not in state["packets"]:
            continue
        row=state["packets"][key]["capsule"]
        session.adopt(output,snapshot/"packets"/(key+".tar.gz"),expected_id=saved["id"],stage=key,
                      expected_artifact_id=row["artifact_id"],expected_sha256=row["sha256"])
    assert read_json(output/"progress.json",1024**2)==state
    return saved["id"]


def native(output,installed):
    from balag import jobs,job_transport,spatial_processed_session as session,spatial_processed_sequence as sequence
    from balag.spatial_processed_field import snapshot_receiver
    from balag.spatial_field_stream import chunk_profile
    from balag.spatial_field_stream_render import render_processed
    from balag.spatial_master_stage_render import render as render_master
    from balag.spatial_master_receiver_render import render as render_ears
    from balag.spatial_master_receiver_transport import export_capsule
    from balag.cli import parser,dispatch
    from scripts.window_pool_probe import deny_processing
    import balag

    output,installed=Path(output).resolve(),Path(installed).resolve()
    assert Path(balag.__file__).parent==installed/"balag"
    t=targets()
    work=output.parent/"session-work"
    work.mkdir()
    root=work/"session"
    state={"contract":"processed-session-native-v1","source_commit":os.environ["BALAG_SOURCE_COMMIT"],
           "all_checks_pass":False,"checks":{},"outcome":"started"}
    try:
        bindings(os.environ["BALAG_PROCESSED_FIELD_INPUT"])
        source=work/"original"
        original=t["inputs"]["full"]
        job_transport.import_job(Path(os.environ["BALAG_PROCESSED_FIELD_INPUT"])/"full-job.tar.gz",source,
            expected_job_id=original["job_id"],expected_sha256=original["sha256"])
        frozen=jobs.artifacts(source)
        value=intent(source)
        assert value["id"]==t["intent_id"] and value["scene_id"]==t["scene_id"]
        assert jobs.implementation_identity()["identity"]==t["source_renderer_identity"]
        sequence.save(value,work/"intent")
        snapshot_receiver(work/"receiver")
        created=dispatch(parser().parse_args(["production","processed-session-create",str(work/"intent"),
            "--intent-id",value["id"],"--receiver",str(work/"receiver"),"--output",str(root),"--json"]))
        state["session_id"]=created["session_id"]
        assert created["session_id"]==t["session_id"]
        def run(max_steps=416):
            return dispatch(parser().parse_args(["production","processed-session-work",str(root),
                "--session-id",created["session_id"],"--pool",str(work/"absent-pool"),
                "--source-job",str(source),"--max-steps",str(max_steps),"--progress","--json"]))
        with deny_processing():
            first=run(4)
            assert first["completed_chunks"]==1 and first["recorded_packets"]==4
            retained={n:r for n,r in facts(root).items() if n.startswith(("sources/","packets/","chunks/0/"))}
            render=session._render
            def failure(*args):
                if args[3:5]==("master",1):
                    raise RuntimeError("Controlled late-session master boundary failure")
                return render(*args)
            with patch.object(session,"_render",side_effect=failure):
                try:
                    run()
                except RuntimeError as error:
                    assert str(error)=="Controlled late-session master boundary failure"
                else:
                    raise AssertionError("Expected real late-stage failure")
            assert session.inspect(root,expected_id=created["session_id"])["next_missing_stage"]=="master-1"
            state["checks"]["real_late_failure_retains_complete_field_and_prefix"]=True
            save=session._write
            def interrupted(directory,name,row):
                if name=="progress.json" and "receiver-1" in row["packets"]:
                    raise RuntimeError("Controlled receiver publication before ledger interruption")
                return save(directory,name,row)
            with patch.object(session,"_write",side_effect=interrupted):
                try:
                    run()
                except RuntimeError as error:
                    assert str(error)=="Controlled receiver publication before ledger interruption"
                else:
                    raise AssertionError("Expected actual publication-before-ledger interruption")
            assert (root/"chunks/1/receiver/receipt.json").is_file()
            assert (root/"packets/receiver-1.tar.gz").is_file()
            with patch.object(session,"_render",side_effect=AssertionError("No new stage execution")), \
                    patch("balag.processed_window_worker._guard",side_effect=AssertionError("No worker access")):
                complete=session.work(root,expected_id=created["session_id"],pool=None)
            assert complete["complete"] and complete["execution"]=="not_started_complete_session"
            assert all(facts(root)[n]==r for n,r in retained.items())
            before=facts(root)
            session.work(root,expected_id=created["session_id"],pool=None)
            assert facts(root)==before and not (work/"absent-pool").exists()
            state["checks"]["published_receiver_adopted_without_stage_or_worker_access"]=True
            state["checks"]["completed_noop_preserves_all_bytes_inodes_mtimes"]=True
            whole_field,whole_master,whole=work/"whole-field",work/"whole-master",work/"whole-receiver"
            render_processed(source,value["scene"],chunk_profile(0,192000),work/"receiver",whole_field)
            render_master(whole_field,value["master_profile"],whole_master)
            render_ears(whole_master,work/"receiver",whole)
        state["comparison"]=compare(root,whole)
        assert jobs.artifacts(source)==frozen
        state["checks"]["original_source_preserved_and_all_synthesis_effect_gain_denied"]=True
        state["whole_capsule"]=export_capsule(whole,output/"whole-receiver.tar.gz")
        state["status"]=session.inspect(root,expected_id=created["session_id"],verify=True)
        script='''import importlib.abc,json,sys
from pathlib import Path
class Deny(importlib.abc.MetaPathFinder):
 def find_spec(self,fullname,path=None,target=None):
  if fullname.split('.')[0] in {'numpy','scipy','soundfile','supriya','modal','pyloudnorm','matplotlib'}:raise AssertionError(fullname)
sys.meta_path.insert(0,Deny())
from scripts.processed_session_probe import recover,facts
from balag import spatial_processed_session as s
root=Path(sys.argv[2]);identity=recover(Path(sys.argv[1]),root)
before=facts(root)
r=s.work(root,expected_id=identity,pool=None)
assert r['execution']=='not_started_complete_session' and facts(root)==before
print(json.dumps(r))
'''
        subprocess.check_output([sys.executable,"-c",script,str(root),str(work/"fresh")],
            env={**os.environ,"PYTHONPATH":str(installed),"BALAG_AUDIO_WORKER":"0"},timeout=180)
        state["checks"]["fresh_packet_only_recovery_and_noop_without_DSP_provider_pool"]=True
        state["loaded_balag_files"]={n:str(Path(m.__file__).resolve()) for n,m in sys.modules.items()
            if n.startswith("balag") and getattr(m,"__file__",None)}
        assert all(Path(p).is_relative_to(installed/"balag") for p in state["loaded_balag_files"].values())
        state.update(outcome="complete",all_checks_pass=True)
    except BaseException:
        state.update(outcome="failed",traceback=traceback.format_exc())
    finally:
        if root.exists():
            saved=output/"session"
            saved.mkdir()
            for name in ("session.json","progress.json"):
                if (root/name).is_file():
                    shutil.copyfile(root/name,saved/name)
            for name in ("intent","receiver","packets","attempts"):
                if (root/name).is_dir():
                    shutil.copytree(root/name,saved/name)
        write(output/"native-attempt.json",state)
    assert sum(p.stat().st_size for p in output.rglob("*") if p.is_file())<=t["maximum_return_bytes"]
    return state["all_checks_pass"]


def verify(directory,commit,output):
    class Deny(importlib.abc.MetaPathFinder):
        def find_spec(self,fullname,path=None,target=None):
            if fullname.split('.')[0] in {'numpy','scipy','soundfile','supriya','modal','pyloudnorm','matplotlib'}:
                raise AssertionError(fullname)
    sys.meta_path.insert(0,Deny())
    from scripts.qualification_transport import unpack
    from scripts.verify_field_public import wheel_files
    from balag.spatial_master_receiver_transport import import_capsule
    directory,output=Path(directory),Path(output)
    controller=json.loads((directory/"controller.json").read_text())
    assert controller["returncode"]==0 and len(controller["provider_stops"])==1 and controller["provider_stops"][0]["state"]=="stopped"
    with tempfile.TemporaryDirectory(dir=output.parent) as folder:
        work=Path(folder)
        unpack(directory/"return.tar.gz",work/"returned",commit)
        state=json.loads((work/"returned/native-attempt.json").read_text())
        attempt=json.loads((work/"returned/attempt.json").read_text())
        assert state["source_commit"]==commit and state["all_checks_pass"] and attempt["all_checks_pass"]
        members=wheel_files(work/"returned",attempt["installed_wheel"],commit)
        identity=recover(work/"returned/session",work/"restored")
        assert identity==state["session_id"]==targets()["session_id"]
        row=state["whole_capsule"]
        import_capsule(work/"returned/whole-receiver.tar.gz",work/"whole",expected_export_id=row["export_id"],expected_sha256=row["sha256"])
        actual=compare(work/"restored",work/"whole")
        assert actual==state["comparison"]
        from balag import spatial_processed_session as session
        assert session.inspect(work/"restored",expected_id=identity,verify=True)==state["status"]
        before=facts(work/"restored")
        result=session.work(work/"restored",expected_id=identity,pool=None)
        assert result["execution"]=="not_started_complete_session" and before==facts(work/"restored")
    assert not {"numpy","scipy","soundfile","supriya","modal"}&sys.modules.keys()
    write(output,{"contract":"processed-session-independent-audit-v1","source_commit":commit,
        "all_checks_pass":True,"installed_members":len(members),"comparison":actual,
        "native_checks":state["checks"],"session_id":identity,"scope":targets()["scope"]})


def verify_graph(directory, output, *, reference=None):
    """Independent closed-capsule audit anchored by SDK-returned result IDs."""

    class NoDSP(importlib.abc.MetaPathFinder):
        def find_spec(self, fullname, path=None, target=None):
            if fullname.split(".")[0] in {
                "numpy",
                "scipy",
                "soundfile",
                "supriya",
                "modal",
                "matplotlib",
                "pyloudnorm",
            }:
                raise AssertionError(fullname)

    sys.meta_path.insert(0, NoDSP())
    import zipfile
    from balag import jobs, spatial_processed_session as session, spatial_master_stage as master

    root = Path(directory)
    returned = root / "returned"
    value = json.loads((returned / "attempt.json").read_text())
    provider = json.loads((root / "provider-observation.json").read_text())
    assert provider["state"] == "stopped"
    public = reference is not None
    comparison = value
    if public:
        from balag import production_graph_remote as remote

        capture = json.loads((root / "capture.json").read_text())
        _, bound = remote._read(root / "handle", capture["handle_id"], verify_input=True)
        remote.read_result(returned / "attempt.json", bound)
        status = remote.inspect(root / "handle", expected_id=capture["handle_id"])
        assert status["complete"] and status["app_id"] == provider["app_id"]
        assert status["last_attempt"]["result_id"] == value["id"]
        comparison = json.loads((Path(reference) / "returned/attempt.json").read_text())
        assert comparison["all_checks_pass"] and comparison["reference_complete"]
        assert comparison["intent_id"] == value["intent_id"]
        assert comparison["session_id"] == value["session_id"]
    else:
        assert value["all_checks_pass"] and value["reference_complete"]
    wheel = value["installed_wheel"]
    path = returned / "wheel" / Path(wheel["file"]).name
    assert jobs._hash_file(path) == {k: wheel[k] for k in ("bytes", "sha256")}
    with zipfile.ZipFile(path) as archive:
        for name, expected in wheel["members"].items():
            assert hashlib.sha256(archive.read(name)).hexdigest() == expected
            suffix = name.removeprefix("balag/")
            source = suffix if suffix.startswith("native/") else "src/balag/" + suffix
            original = subprocess.check_output(
                ["git", "show", value["source_commit"] + ":" + source]
            )
            assert hashlib.sha256(original).hexdigest() == expected
    intent = json.loads((returned / "intent/intent.json").read_text())
    reports = {}
    metadata = root / "component-results"
    if not metadata.exists():
        metadata = returned / "component-results"
    producer = jobs.digest(
        subprocess.check_output(
            ["git", "show", value["source_commit"] + ":src/balag/processed_graph_component.py"],
            text=True,
        )
    )
    for key, event in value["components"].items():
        result = jobs._unseal(json.loads((metadata / (key + ".json")).read_text()), "id")
        assert (
            result["id"] == event["result_id"]
            and result["task_id"] == event["task_id"]
            and result["source_commit"] == value["source_commit"]
            and result["session_id"] == value["session_id"]
            and result["stage"] == key
        )
        assert result["producer_id"] == producer
        packet = returned / "packets" / (key + ".tar.gz")
        assert jobs._hash_file(packet, maximum=512 * 1024**2) == {
            k: result["capsule"][k] for k in ("bytes", "sha256")
        }
        reports[key] = result
    with tempfile.TemporaryDirectory(prefix="graph-audit-", dir=root) as folder:
        studio = Path(folder) / "session"
        created = session.create(
            returned / "intent", returned / "receiver", studio, expected_intent_id=intent["id"]
        )
        assert created["session_id"] == value["session_id"]
        with session.adoption_batch(studio, expected_id=value["session_id"]) as adopt:
            for key, kind, item in session._specs(intent):
                row = reports[key]["capsule"]
                adopt(
                    returned / "packets" / (key + ".tar.gz"),
                    stage=key,
                    expected_artifact_id=row["artifact_id"],
                    expected_sha256=row["sha256"],
                )
        assert session.inspect(studio, expected_id=value["session_id"], verify=True)["complete"]
        for row in intent["chunks"]:
            i = row["index"]
            record, plan = master.read_export(studio / "chunks" / str(i) / "master")
            from balag.spatial_field_stream_export import read_export as read_field

            assert (
                read_field(studio / "chunks" / str(i) / "field")[0]["files"]["field.wav"]
                == comparison["compared"][str(i)]["field"]
            )
            assert record["files"]["speakers.wav"] == comparison["compared"][str(i)]["master"]
            assert record["state_out_id"] == comparison["compared"][str(i)]["state_out_id"]
        if public:
            from balag import master_programme

            published = master_programme.create(studio, Path(folder) / "programme",
                expected_session_id=value["session_id"])
            assert published == value["programme"]

    def overlap(a, b):
        a, b = a["detail"], b["detail"]
        return (
            max(
                0,
                min(a["render_finished_utc_ns"], b["render_finished_utc_ns"])
                - max(a["render_started_utc_ns"], b["render_started_utc_ns"]),
            )
            / 1e9
        )

    fields = [r for k, r in reports.items() if k.startswith("field-")]
    masters = [r for k, r in reports.items() if k.startswith("master-")]
    report = {
        "contract": "production-graph-independent-audit-v1" if public else "processed-graph-independent-audit-v2",
        "source_commit": value["source_commit"],
        "session_id": value["session_id"],
        "intent_id": value["intent_id"],
        "provider": provider,
        "all_checks_pass": True,
        "installed_wheel_members_verified": len(wheel["members"]),
        "components": len(reports),
        "master_chunks": len(intent["chunks"]),
        "sample_frames": intent["processing_original_frames"][1],
        "sdk_result_id_and_capsule_hash_chain_verified": True,
        "all_components_independently_adopted": True,
        "master_pcm_matches_remote_serial_reference": True,
        "maximum_pairwise_field_render_overlap_seconds": max(
            (overlap(a, b) for i, a in enumerate(fields) for b in fields[i + 1 :]), default=0
        ),
        "maximum_master_field_render_overlap_seconds": max(
            (overlap(a, b) for a in masters for b in fields), default=0
        ),
        "referenced_child_producer_containers": len(
            {r["provider_task_id"] for r in reports.values()}
        ),
        "render_timings_scope": "Referenced component producer intervals, retained unchanged on recovery; not new rendering on a retry.",
        "submitted_stages": [e["stage"] for e in value["events"] if e["event"] == "submitted"],
        "recovered_stages": [e["stage"] for e in value["events"] if e["event"] == "recovered"],
        "coordinator_scheduler": None if public else value["graph_result"]["scheduler"],
        "scope": "Actual production graph and saved-programme identity against the retained small-fixture serial reference. Explicit qualification-only capsule download and independent adoption; no implicit production audio download, full movement speedup, beta release or Atmos delivery." if public else "Actual private Modal components and fresh serial reference on a small owned fixture. Independently verified SDK-result ID/capsule hash chain, closed source/field/master ownership, master PCM/state and installed source. No full movement speedup, beta release or Atmos delivery.",
    }
    if public:
        report.update(handle_id=value["handle_id"], graph_key=value["graph_key"],
            ownership=value["ownership"], programme_id=value["programme"]["programme_id"],
            independent_programme_identity_verified=True,
            graph_work_and_programme_publication_seconds=value["wall_seconds"],
            programme_cache_hit=value["programme_cache_hit"])
        journal_path = root / "ownership-journal.json"
        if journal_path.exists():
            from balag import render_ownership as ownership

            journal = json.loads(journal_path.read_text())
            epoch = value["ownership"]["epoch"]
            assert len(journal) == 2 * epoch + 1
            for index in range(epoch + 1):
                owner = ownership._owner(journal[f"render-owner:{index:06d}"], index)
                if index == epoch:
                    assert owner == value["ownership"]
                else:
                    release = jobs._unseal(journal["render-release:" + owner["token"]], "id")
                    assert release["contract"] == ownership.RELEASE
                    assert release["owner_id"] == owner["id"]
                    assert release["observation"]["app_id"] == owner["app_id"]
                    assert release["observation"]["state"] == "stopped"
            report["durable_stopped_owner_handover_verified"] = True
    assert not {"numpy", "scipy", "soundfile", "supriya", "modal"} & sys.modules.keys()
    write(output, report)
    print(json.dumps(report, indent=2))


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("command",choices=("prepare","native","child","qualify","verify","verify-graph","verify-production-graph"))
    p.add_argument("--reference", help="Retained actual serial-comparison graph fixture for production qualification")
    for name in ("output","directory","installed","commit"):
        p.add_argument("--"+name,required=name=="output")
    a=p.parse_args()
    if a.command=="native":
        raise SystemExit(0 if native(a.output,a.installed) else 1)
    elif a.command=="child":
        from scripts.processed_field_probe import child
        child(a.output,native_script=__file__,gate_contract="processed-session-installed-wheel-v1")
    elif a.command=="qualify":
        from scripts.processed_field_probe import qualify
        qualify(a.output,a.directory,input_check=bindings,modal_script="scripts/modal_processed_session_probe.py")
    elif a.command=="verify-graph":
        verify_graph(a.directory,a.output)
    elif a.command=="verify-production-graph":
        if not a.reference:
            p.error("Production graph qualification requires an explicit retained serial reference")
        verify_graph(a.directory,a.output,reference=a.reference)
    elif a.command=="verify":
        verify(a.directory,a.commit,a.output)
    else:
        prepare(a.output)
