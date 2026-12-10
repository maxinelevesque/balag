"""Remote isolated wheel build/install with exact package-source inventory."""

import hashlib
from contextlib import redirect_stdout
import os
from pathlib import Path
import shutil
import sys
import zipfile


def build_install(source, work, output, label):
    if os.environ.get('BALAG_AUDIO_WORKER') != '1':
        raise ValueError('Public wheel qualification is remote-worker-only')
    source, work, output = map(Path, (source, work, output))
    work.mkdir(parents=True)
    from scripts.ci_stream import run_checked
    from scripts.build_studio_public_probe import LogTee
    def run(command, phase, timeout):
        with (output / ('wheel-' + label + '-' + phase + '.log')).open('w') as log:
            with redirect_stdout(LogTee(log, sys.stdout)):
                run_checked(command, cwd=source, env=dict(os.environ), timeout=timeout, phase='wheel-' + label + '-' + phase)
    wheel_dir = work / 'wheel'
    run(['nice', '-n', '10', 'uv', 'build', '--wheel', '--out-dir', str(wheel_dir)], 'build', 240)
    wheels = list(wheel_dir.glob('*.whl'))
    assert len(wheels) == 1
    wheel = wheels[0]
    members = {}
    with zipfile.ZipFile(wheel) as archive:
        names = archive.namelist()
        assert len(names) < 2048 and len(names) == len(set(names))
        assert not any(n.endswith(('.so', '.o', '.wav', '.mp3', '.sofa', '.pyc', '.env', '.key'))
                       or '__pycache__' in n or '.balag-cache' in n for n in names)
        for name in names:
            if not name.startswith('balag/') or name.endswith('/'):
                continue
            suffix = name.removeprefix('balag/')
            path = source / (suffix if suffix.startswith('native/') else 'src/balag/' + suffix)
            assert path.is_file() and not path.is_symlink()
            hashed = hashlib.sha256(archive.read(name)).hexdigest()
            assert hashed == hashlib.sha256(path.read_bytes()).hexdigest(), name
            members[name] = hashed
        required = {'balag/' + p.relative_to(source / 'src/balag').as_posix()
                    for p in (source / 'src/balag').rglob('*') if p.suffix in ('.py', '.json')}
        required |= {'balag/' + p.relative_to(source).as_posix()
                     for p in (source / 'native').rglob('*') if p.suffix in ('.cpp', '.hpp')}
        assert required <= members.keys()
    installed = work / 'installed'
    run(['nice', '-n', '10', 'uv', 'pip', 'install', '--python', sys.executable,
         '--no-deps', '--target', str(installed), str(wheel)], 'install', 180)
    destination = output / 'wheels' / label / wheel.name
    destination.parent.mkdir(parents=True)
    shutil.copyfile(wheel, destination)
    return installed, {'file': destination.relative_to(output).as_posix(), 'bytes': destination.stat().st_size,
                       'sha256': hashlib.sha256(destination.read_bytes()).hexdigest(), 'members': members}
