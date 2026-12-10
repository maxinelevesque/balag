"""Independent master export on persistent Modal storage; no full session upload."""

import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import time

import modal

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT)]
from scripts.expanded_transport import extract_source, stream_pack, receive_pack  # noqa:E402
from scripts.qualification_transport import pack  # noqa:E402
from scripts.modal_circuit_probe import worker, worker_base  # noqa:E402
from scripts.modal_music_pack import _run_stage  # noqa:E402
from scripts.ci_stream import run_checked  # noqa:E402

if os.environ.get("BALAG_MASTER_PROGRAMME_INPUT") and modal.is_local():
    from scripts.honey_modal_upload import configure
    configure()

app = modal.App("balag-master-export")
volume = modal.Volume.from_name("balag-render-artifacts-v1", create_if_missing=True, version=2)
owners = modal.Dict.from_name("balag-render-owners-v1", create_if_missing=True)
image = worker.add_local_python_source(
    "scripts.expanded_transport",
    "scripts.qualification_transport",
    "scripts.modal_circuit_probe",
    "scripts.modal_music_pack",
    "scripts.synthesis_limits",
    "scripts.ci_stream",
)
ATMOS_UPLOAD_MODE = os.environ.get('BALAG_MASTER_ATMOS_UPLOAD') == '1'
# Build steps (the pinned AWS SDK install) must precede add_local_*: Modal refuses a
# build step after mounted local files (the first live Atmos dispatch, 2026-12-09).
upload_image = worker_base.pip_install_from_requirements(
    str(ROOT / "scripts/atmos_upload_requirements.txt")
).add_local_python_source(
    "scripts.expanded_transport", "scripts.qualification_transport",
    "scripts.modal_circuit_probe", "scripts.modal_music_pack", "scripts.synthesis_limits",
    "scripts.ci_stream", "scripts.processed_remote_setup", "scripts.programme_atmos_upload",
    "scripts.master_programme_atmos_source", "scripts.aws_atmos_content", "scripts.programme_atmos_encoding",
) if ATMOS_UPLOAD_MODE else image
source = os.environ.get("BALAG_MASTER_PROGRAMME_INPUT")
if source:
    image = image.add_local_dir(source, remote_path="/programme-input", copy=False)


@app.function(
    image=image, volumes={"/artifacts": volume}, memory=3072, cpu=2, timeout=900, max_containers=1
)
def export(archive, commit, programme_id, has_input):
    volume.reload()
    with tempfile.TemporaryDirectory(prefix="master-export-") as folder:
        root = Path(folder)
        extract_source(archive, root, expected_commit=commit)
        env = {
            k: os.environ[k]
            for k in ("PATH", "HOME", "LANG", "LC_ALL", "TMPDIR")
            if k in os.environ
        }
        env.update(
            BALAG_AUDIO_WORKER="1",
            BALAG_SOURCE_COMMIT=commit,
            MODAL_TASK_ID=os.environ.get("MODAL_TASK_ID", "missing"),
            OPENBLAS_NUM_THREADS="1",
            OMP_NUM_THREADS="1",
            MKL_NUM_THREADS="1",
            NUMEXPR_NUM_THREADS="1",
            UV_CONCURRENT_DOWNLOADS="1",
            UV_CONCURRENT_BUILDS="1",
            PYTHONPATH=str(root),
        )
        _run_stage(["uv", "sync", "--locked"], root, env, "programme-dependency-sync", 240)
        bootstrap = """from pathlib import Path
from scripts.spatial_public_wheel import build_install
root=Path.cwd();output=root/'wheel-evidence';output.mkdir()
installed,wheel=build_install(root,root/'wheel-build',output,'programme')
import json
(output/'wheel.json').write_text(json.dumps(wheel))
"""
        _run_stage(["uv", "run", "python", "-c", bootstrap], root, env, "programme-wheel", 300)
        output = root / "output"
        command = [
            "nice",
            "-n",
            "10",
            "uv",
            "run",
            "python",
            "-I",
            str(root / "scripts/master_programme_export_child.py"),
            "--installed",
            str(root / "wheel-build/installed"),
            "--cache",
            "/artifacts/programmes",
            "--programme-id",
            programme_id,
            "--output",
            str(output),
        ]
        if has_input:
            command += ["--input", "/programme-input"]
        preparation = command.copy()
        preparation[preparation.index("--output") + 1] = str(root / "prepared")
        preparation.append("--prepare-only")
        run_checked(preparation, cwd=root, env=env, phase="master-programme-cache", timeout=180)
        # Make the closed programme durable before codec work can fail or expire.
        volume.commit()
        prepared = json.loads((root / "prepared/prepared.json").read_text())
        if has_input:
            command = command[:-2]
        t = time.monotonic()
        run_checked(command, cwd=root, env=env, phase="master-programme-consumer", timeout=600)
        volume.commit()
        state = json.loads((output / "attempt.json").read_text())
        state["programme_cache_hit"] = prepared["programme_cache_hit"]
        state["cache_prepare_times"] = prepared["times"]
        state["programme_committed_before_consumer"] = True
        state["committed_consumer_wall_seconds"] = time.monotonic() - t
        wheel = json.loads((root / "wheel-evidence/wheel.json").read_text())
        state["installed_wheel"] = wheel
        wheel_path = root / "wheel-evidence" / wheel["file"]
        (output / "wheel").mkdir()
        shutil.copyfile(wheel_path, output / "wheel" / wheel_path.name)
        (output / "attempt.json").write_text(json.dumps(state, indent=2) + "\n")
        receipt = pack(output, root / "return.tar.gz", commit)
        yield from stream_pack(root / "return.tar.gz", receipt)


@app.function(image=upload_image, volumes={"/artifacts":volume}, memory=3072, cpu=2,
              timeout=1800, max_containers=1, single_use_containers=True)
def atmos_upload(archive, commit, spec, grant, ownership):
    if owners.get(f"render-owner:{ownership['epoch']:06d}") != ownership:
        raise ValueError('Atmos upload has no matching render ownership.')
    import boto3
    import botocore
    from botocore.config import Config
    # Explicit key from the named Modal secret; no profile/instance-role fallback.
    # A session token is optional: present only for temporary credentials.
    session = boto3.Session(aws_access_key_id=os.environ['AWS_ACCESS_KEY_ID'],
        aws_secret_access_key=os.environ['AWS_SECRET_ACCESS_KEY'],
        aws_session_token=os.environ.get('AWS_SESSION_TOKEN') or None, region_name='us-east-2')
    config = Config(retries={'total_max_attempts':1},connect_timeout=15,read_timeout=900)
    identity = session.client('sts',config=config).get_caller_identity()
    if (identity['Account'] != spec['bucket'].split('-')[2]
            or not identity['Arn'].endswith(':user/balag-atmos')):
        raise ValueError('Reject an unexpected AWS principal before source upload.')
    client = session.client('s3',config=config)
    volume.reload()
    with tempfile.TemporaryDirectory(prefix='atmos-source-upload-') as folder:
        root = Path(folder)
        from scripts.processed_remote_setup import setup, bind_coordinator
        env, wheel = setup(root,archive,commit)
        installed = bind_coordinator(root,env)
        from balag import jobs
        from balag.render_calls import save
        from balag.bounded_io import read_json
        from scripts import programme_atmos_upload as delivery
        jobs._unseal(grant,'id')
        if (grant.get('contract') != 'atmos-upload-grant-v1' or grant.get('request_id') != spec['id']
                or grant.get('programme_id') != spec['programme_id']
                or grant.get('ceiling_us_cents') != 1000 or grant.get('reserved_us_cents') != 200):
            raise ValueError('Atmos upload lacks its exact existing-budget reservation.')
        # Modal mounts the Volume through a symlink; bounded readers refuse symlinked directories.
        cache = Path('/artifacts').resolve()/'atmos-source-metadata'
        cache.mkdir(exist_ok=True)
        scratch = root/'source-scratch'
        scratch.mkdir()

        def convert(programme_id, destination):
            command = ['nice','-n','10',str(root/'.venv/bin/python'),'-I',
                str(root/'scripts/master_programme_atmos_source.py'),'--installed',str(installed),
                '--cache','/artifacts/programmes','--programme-id',programme_id,'--output',str(destination)]
            run_checked(command,cwd=root,env=env,phase='atmos-source-convert',timeout=900)
            return read_json(destination/'export.json',256*1024)

        value = None
        if spec.get('delivery') == 'official-atmos':
            from scripts.programme_atmos_encoding import recorded_inputs
            value = recorded_inputs(spec,cache)
        if value is None:
            value = delivery.upload(spec,cache,scratch,client,convert=convert,
                                    picture=delivery.make_picture,commit=volume.commit)
        official = {}
        if spec.get('delivery') == 'official-atmos':
            from scripts.programme_atmos_encoding import encode
            from botocore.validate import validate_parameters
            from scripts.programme_atmos_encoding import request as encoding_request
            encoder = session.client('mediaconvert',config=config)
            request, _ = encoding_request(spec,value)
            validate_parameters(request,encoder.meta.service_model.operation_model('CreateJob').input_shape)
            official = {'official_atmos':encode(spec,value,cache,encoder,client,commit=volume.commit)}
        output = root/'output'
        output.mkdir()
        if official:
            from scripts.programme_atmos_encoding import download
            result = official['official_atmos']
            official['official_media'] = download(result,output/result['output_uri'].rsplit('/',1)[1],
                                                  client,bucket=spec['bucket'])
        save(output/'attempt.json',{'contract':'master-programme-atmos-upload-result-v1',
            'programme_id':spec['programme_id'],'source_commit':commit,'upload':value,
            **official,
            'installed_wheel':wheel,'sdk':{'boto3':boto3.__version__,'botocore':botocore.__version__},
            'provider_task_id':os.environ.get('MODAL_TASK_ID','missing'),
            'source_restore':'not_started','master_processing':'not_started',
            'scope':('Official static7.1.4encoding with compact MP4 returned; decoded levels/device/height qualification remain separate.'
                     if official else 'Render-host saved-master conversion and server-checksummed S3 inputs; no encoding job or Atmos acceptance.')})
        destination = output/wheel['file']
        destination.parent.mkdir(parents=True)
        shutil.copyfile(root/'wheel-evidence'/wheel['file'],destination)
        receipt = pack(output,root/'return.tar.gz',commit)
        yield from stream_pack(root/'return.tar.gz',receipt)


@app.local_entrypoint()
def main(handle: str, handle_id: str, attempt_index: int):
    from balag import production_programme_remote as remote, jobs
    from balag.processed_session_wire import save
    from balag.spatial_master_stage import seal

    root, bound = remote._read(handle, handle_id)
    source = os.environ.get("BALAG_MASTER_PROGRAMME_INPUT")
    if source:
        from balag.master_programme import read

        read(source, expected_id=bound["programme_id"])
    if jobs._hash_file(root / "engine.tar.gz", maximum=32 * 1024**2) != bound["engine"]:
        raise ValueError("Programme export captured engine changed")
    if not isinstance(app.app_id, str) or not app.app_id.startswith("ap-"):
        raise ValueError("Exact export provider must be recorded before invocation")
    save(
        root,
        f"attempt-{attempt_index:03d}-provider.json",
        seal({"handle_id": handle_id, "attempt_index": attempt_index, "app_id": app.app_id}),
    )
    from scripts.modal_render_ownership import claim
    ownership = claim(owners, volume, app_id=app.app_id,
        description=remote.APP_DESCRIPTION, request_id=handle_id)
    save(root, f"attempt-{attempt_index:03d}-owner.json", ownership)
    returned = root / f"attempt-{attempt_index:03d}-return.tar.gz"
    if bound['contract'] == remote.UPLOAD_CONTRACT:
        if not ATMOS_UPLOAD_MODE:
            raise ValueError('Atmos input upload requires its captured controller image mode.')
        from balag.bounded_io import read_json
        grant = read_json(root/f'attempt-{attempt_index:03d}-grant.json')
        secret = modal.Secret.from_name('balag-atmos-aws',
            required_keys=['AWS_ACCESS_KEY_ID','AWS_SECRET_ACCESS_KEY'])
        frames = atmos_upload.with_options(secrets=[secret]).remote_gen(
            (root/'engine.tar.gz').read_bytes(),bound['source_commit'],bound['atmos_request'],grant,ownership)
    else:
        frames = export.remote_gen((root/'engine.tar.gz').read_bytes(),bound['source_commit'],
                                   bound['programme_id'],bool(source))
    receive_pack(
        frames,
        returned,
        bound["source_commit"],
    )
    closed = remote._recover_return(root, bound, {"index": attempt_index})
    if closed is None:
        raise ValueError("Saved-master export has no authenticated closed return")
    result = closed[1]
    print("MASTER_PROGRAMME_EXPORT=" + json.dumps(result), flush=True)
