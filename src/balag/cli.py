"""Stateless agent CLI. Imports of numeric/audio stacks happen only on demand."""
import argparse
import json
import sys
from pathlib import Path

from . import __version__
from .errors import BalagError
from .project import load
from .runtime import limit_threads


class ArgumentParser(argparse.ArgumentParser):
    def error(self, message):
        if "--json" in sys.argv:
            print(json.dumps({"ok": False, "error": message, "type": "UsageError"}))
            raise SystemExit(2)
        super().error(message)


def common(parser):
    parser.add_argument("--json", action="store_true", default=argparse.SUPPRESS,
                        help="Emit one JSON result or error")
    parser.add_argument("--project", default=argparse.SUPPRESS, help="Project directory (default .)")
    return parser


def parser():
    p = common(ArgumentParser(prog="balag"))
    p.add_argument("--version", action="version", version=__version__)
    commands = p.add_subparsers(dest="command", required=True)
    spatial = common(commands.add_parser('spatial', help='Spatial scenes, receiver reports and explicit field exports'))
    spatial_actions = spatial.add_subparsers(dest='action', required=True)
    spatial_inspect = common(spatial_actions.add_parser('inspect'))
    spatial_inspect.add_argument('scene', help='Versioned spatial scene JSON')
    spatial_inspect.add_argument('--detail', choices=('summary', 'full'), default='summary')
    spatial_inspect.add_argument('--max-bytes', type=int, default=12000)
    for action in ('master-plan', 'master-render'):
        item = common(spatial_actions.add_parser(action, help='Bind/render a final5.1master chunk with verified original-clock predecessor'))
        item.add_argument('directory')
        item.add_argument('--profile', required=True)
        item.add_argument('--frames', nargs=2, type=int)
        item.add_argument('--predecessor')
        item.add_argument('--predecessor-id')
        if action == 'master-render':
            item.add_argument('--output', required=True)
    item = common(spatial_actions.add_parser('master-inspect', help='Verify actual closed master bytes/state/history without DSP'))
    item.add_argument('directory')
    item.add_argument('--max-bytes', type=int, default=12000)
    item = common(spatial_actions.add_parser('master-pack', help='Freeze a complete master checkpoint capsule without DSP'))
    item.add_argument('directory')
    item.add_argument('--output', required=True)
    item = common(spatial_actions.add_parser('master-unpack', help='Restore a master checkpoint using external export and archive identities'))
    item.add_argument('archive')
    item.add_argument('--output', required=True)
    item.add_argument('--export-id', required=True)
    item.add_argument('--sha256', required=True)
    for action in ('master-receiver-plan', 'master-receiver-render'):
        item = common(spatial_actions.add_parser(action, help='Reference headphones from actual mastered speakers and saved history'))
        item.add_argument('directory')
        item.add_argument('--receiver', required=True)
        item.add_argument('--profile')
        if action == 'master-receiver-render':
            item.add_argument('--output', required=True)
    item = common(spatial_actions.add_parser('master-receiver-inspect', help='Verify closed mastered-speaker headphone bytes and receiver bindings'))
    item.add_argument('directory')
    item.add_argument('--max-bytes', type=int, default=12000)
    item = common(spatial_actions.add_parser('master-receiver-pack', help='Freeze exact mastered-speaker headphones, history and licensed receiver inputs'))
    item.add_argument('directory')
    item.add_argument('--output', required=True)
    item = common(spatial_actions.add_parser('master-receiver-unpack', help='Restore closed mastered-speaker headphones with external export/archive IDs'))
    item.add_argument('archive')
    item.add_argument('--output', required=True)
    item.add_argument('--export-id', required=True)
    item.add_argument('--sha256', required=True)
    spatial_metrics = common(spatial_actions.add_parser('metrics', help='Verify bound ear audio and list reported digital metrics; no decoding'))
    spatial_metrics.add_argument('receipt')
    spatial_metrics.add_argument('--scope', choices=('mix', 'all'), default='mix')
    spatial_metrics.add_argument('--max-bytes', type=int, default=12000)
    spatial_assess = common(spatial_actions.add_parser('assess', help='Evaluate explicit pose/metric targets; unavailable or missing values fail'))
    spatial_assess.add_argument('receipts', nargs='+')
    spatial_assess.add_argument('--targets', required=True)
    spatial_assess.add_argument('--max-bytes', type=int, default=12000)
    spatial_response = common(spatial_actions.add_parser('response-inspect', help='Verify stored early-room response/component bytes and expose actual receiver observations; no DSP'))
    spatial_response.add_argument('receipt')
    spatial_response.add_argument('--max-bytes', type=int, default=12000)
    for action in ('response-rebind-plan', 'response-rebind'):
        item = common(spatial_actions.add_parser(action, help='Verify/rebind exact model-generated room response semantics; no DSP'))
        item.add_argument('receipt')
        item.add_argument('--origin-scene', required=True)
        item.add_argument('--scene', required=True, help='Target static early-room scene')
        item.add_argument('--source', required=True)
        item.add_argument('--pose', required=True)
        item.add_argument('--runtime', required=True, help='Explicit resolved response runtime JSON; not inferred locally')
        item.add_argument('--filter-metadata', help='Resolved measured-head filter metadata JSON; omit only for pressure probes')
        if action == 'response-rebind':
            item.add_argument('--plan-id', required=True)
            item.add_argument('--output', required=True, help='New four-file response directory')
    spatial_job_plan = common(spatial_actions.add_parser('job-plan', help='Verify an opted-in job, receiver cache and return budget; no DSP'))
    spatial_job_plan.add_argument('directory')
    spatial_job_plan.add_argument('--max-bytes', type=int, default=12000)
    field_plan = common(spatial_actions.add_parser('field-plan', help='Bind a static field profile to verified canonical audio; no DSP'))
    field_plan.add_argument('directory')
    field_plan.add_argument('--profile', required=True)
    field_plan.add_argument('--max-bytes', type=int, default=12000)
    stream_plan = common(spatial_actions.add_parser('field-stream-plan', help='Bind sampled motion/projections and global crop/history to verified canonical audio; no DSP'))
    stream_plan.add_argument('directory')
    stream_plan.add_argument('--profile', required=True)
    stream_plan.add_argument('--max-bytes', type=int, default=12000)
    item = common(spatial_actions.add_parser('processed-receiver-create', help='Snapshot the exact licensed rendering-filter inputs separately from source jobs; no DSP'))
    item.add_argument('output')
    item.add_argument('--dataset')
    item = common(spatial_actions.add_parser('ensemble-inspect', help='Inspect scene8 structure/ownership; geometry admission requires a field request'))
    item.add_argument('scene')
    item.add_argument('--detail', choices=('summary','full'), default='summary')
    item.add_argument('--max-bytes', type=int, default=12000)
    item = common(spatial_actions.add_parser('processed-field-plan', help='Bind complete processed outputs, original-clock FIR support and receiver inputs; no DSP'))
    item.add_argument('directory')
    item.add_argument('--scene', required=True)
    item.add_argument('--profile', required=True)
    item.add_argument('--receiver', required=True)
    item.add_argument('--max-bytes', type=int, default=131072)
    item = common(spatial_actions.add_parser('processed-field-render', help='Render an explicit processed-output field chunk on an authorized worker'))
    item.add_argument('directory')
    item.add_argument('--scene', required=True)
    item.add_argument('--profile', required=True)
    item.add_argument('--receiver', required=True)
    item.add_argument('--output', required=True)
    for action in ('processed-field-inspect', 'processed-field-pack', 'processed-field-unpack'):
        item = common(spatial_actions.add_parser(action, help='Inspect or transfer an explicitly typed processed-output field export; no DSP'))
        item.add_argument('directory')
        if action == 'processed-field-inspect':
            item.add_argument('--max-bytes', type=int, default=12000)
        else:
            item.add_argument('--output', required=True)
        if action == 'processed-field-unpack':
            item.add_argument('--export-id', required=True)
            item.add_argument('--sha256', required=True)
    sequence_plan = common(spatial_actions.add_parser('field-sequence-plan', help='Bind a bounded original-clock sequence of field checkpoints; no DSP'))
    sequence_plan.add_argument('directory')
    sequence_plan.add_argument('--profile', required=True)
    sequence_plan.add_argument('--max-bytes', type=int, default=131072)
    sequence_cache = common(spatial_actions.add_parser('field-sequence-cache-init', help='Initialize source-bound field checkpoints without rendering'))
    sequence_cache.add_argument('directory')
    sequence_cache.add_argument('--profile', required=True)
    sequence_cache.add_argument('--output', required=True)
    sequence_cache_inspect = common(spatial_actions.add_parser('field-sequence-cache-inspect', help='Inspect every claimed completed field checkpoint; no DSP'))
    sequence_cache_inspect.add_argument('directory')
    sequence_adopt = common(spatial_actions.add_parser('field-sequence-cache-adopt', help='Adopt an exact restored field checkpoint without rendering'))
    sequence_adopt.add_argument('directory')
    sequence_adopt.add_argument('--index', type=int, required=True)
    sequence_adopt.add_argument('--chunk', required=True)
    sequence_render = common(spatial_actions.add_parser('field-sequence-render', help='Render absent original-clock checkpoints on an authorized worker'))
    sequence_render.add_argument('directory')
    sequence_render.add_argument('--profile', required=True)
    sequence_render.add_argument('--cache', required=True)
    sequence_render.add_argument('--stop-after-chunks', type=int)
    sequence_export = common(spatial_actions.add_parser('field-sequence-export', help='Checkpoint/resume and publish a continuous sequence on an authorized worker'))
    sequence_export.add_argument('directory')
    sequence_export.add_argument('--profile', required=True)
    sequence_export.add_argument('--cache', required=True)
    sequence_export.add_argument('--output', required=True)
    sequence_export.add_argument('--stop-after-chunks', type=int)
    sequence_inspect = common(spatial_actions.add_parser('field-sequence-inspect', help='Verify a complete sequence and its actual checkpoint/PCM/MP3 bindings; no DSP'))
    sequence_inspect.add_argument('directory')
    sequence_pack = common(spatial_actions.add_parser('field-sequence-pack', help='Freeze an indexed cache/export snapshot using bounded field capsules; no DSP'))
    sequence_pack.add_argument('directory')
    sequence_pack.add_argument('--kind', choices=('cache','export'), required=True)
    sequence_pack.add_argument('--output', required=True)
    sequence_unpack = common(spatial_actions.add_parser('field-sequence-unpack', help='Restore an indexed snapshot using explicit snapshot and manifest hashes; no DSP'))
    sequence_unpack.add_argument('directory')
    sequence_unpack.add_argument('--snapshot-id', required=True)
    sequence_unpack.add_argument('--sha256', required=True, help='SHA256 of manifest.json')
    sequence_unpack.add_argument('--output', required=True)
    field_export = common(spatial_actions.add_parser('field-export', help='Render an explicit field/speaker export on an authorized audio worker'))
    field_export.add_argument('directory')
    field_export.add_argument('--profile', required=True)
    field_export.add_argument('--output', required=True)
    field_inspect = common(spatial_actions.add_parser('field-inspect', help='Verify saved field/speaker channels and derivatives; no DSP'))
    field_inspect.add_argument('directory')
    field_inspect.add_argument('--detail', choices=('summary','full'), default='summary')
    field_inspect.add_argument('--max-bytes', type=int, default=12000)
    field_pack = common(spatial_actions.add_parser('field-pack', help='Freeze a verified field export into a bounded capsule; no DSP'))
    field_pack.add_argument('directory')
    field_pack.add_argument('--output', required=True)
    field_unpack = common(spatial_actions.add_parser('field-unpack', help='Restore a field capsule using explicit export and archive identities; no DSP'))
    field_unpack.add_argument('archive')
    field_unpack.add_argument('--export-id', required=True)
    field_unpack.add_argument('--sha256', required=True)
    field_unpack.add_argument('--output', required=True)
    stream_export = common(spatial_actions.add_parser('field-stream-export', help='Render an explicit global-clock field/crop on an authorized worker'))
    stream_export.add_argument('directory')
    stream_export.add_argument('--profile', required=True)
    stream_export.add_argument('--output', required=True)
    stream_inspect = common(spatial_actions.add_parser('field-stream-inspect', help='Verify saved field/context/filter-bank bytes; no DSP'))
    stream_inspect.add_argument('directory')
    stream_inspect.add_argument('--detail', choices=('summary','full'), default='summary')
    stream_inspect.add_argument('--max-bytes', type=int, default=12000)
    stream_pack = common(spatial_actions.add_parser('field-stream-pack', help='Freeze a closed field stream capsule; no DSP'))
    stream_pack.add_argument('directory')
    stream_pack.add_argument('--output', required=True)
    stream_unpack = common(spatial_actions.add_parser('field-stream-unpack', help='Restore a field stream using external identities; no DSP'))
    stream_unpack.add_argument('archive')
    stream_unpack.add_argument('--export-id', required=True)
    stream_unpack.add_argument('--sha256', required=True)
    stream_unpack.add_argument('--output', required=True)
    item = common(spatial_actions.add_parser('surround-plan', help='Plan continuous5.1from a verified field sequence; no encoding or device acceptance'))
    item.add_argument('directory')
    item.add_argument('--profile',required=True)
    item = common(spatial_actions.add_parser('surround-export', help='Worker-only continuous5.1MP4 delivery from a verified saved field sequence'))
    item.add_argument('directory')
    item.add_argument('--profile',required=True)
    item.add_argument('--output',required=True)
    item = common(spatial_actions.add_parser('surround-inspect', help='Inspect closed surround bytes, container descriptors and bound worker observations; no decoding'))
    item.add_argument('directory')
    item = common(spatial_actions.add_parser('surround-pack', help='Freeze a closed consumer surround export; no codecs'))
    item.add_argument('directory')
    item.add_argument('--output',required=True)
    item = common(spatial_actions.add_parser('surround-unpack', help='Restore consumer surround with explicit archive and export identities; no codecs'))
    item.add_argument('archive')
    item.add_argument('--export-id',required=True)
    item.add_argument('--sha256',required=True)
    item.add_argument('--output',required=True)
    for action in ('speaker-plan','speaker-export','speaker-inspect','speaker-pack'):
        item = common(spatial_actions.add_parser(action, help='Explicit source-bound7.1.4PCM delivery; encoding/device validation stays separate'))
        item.add_argument('directory')
        if action in ('speaker-plan','speaker-export'):
            item.add_argument('--profile',required=True)
        if action in ('speaker-export','speaker-pack'):
            item.add_argument('--output',required=True)
    item = common(spatial_actions.add_parser('speaker-unpack',help='Restore a closed speaker delivery using explicit capsule/export hashes'))
    item.add_argument('archive')
    item.add_argument('--export-id',required=True)
    item.add_argument('--sha256',required=True)
    item.add_argument('--output',required=True)
    for action in ('adm-plan','adm-export','adm-inspect','adm-pack'):
        item = common(spatial_actions.add_parser(action, help='Bounded source-bound ADM BWF candidate; encoder/device validation is separate'))
        item.add_argument('directory')
        if action in ('adm-plan','adm-export'):
            item.add_argument('--profile',required=True)
        if action in ('adm-export','adm-pack'):
            item.add_argument('--output',required=True)
    item = common(spatial_actions.add_parser('adm-unpack',help='Restore a closed ADM master capsule using external identities'))
    item.add_argument('archive')
    item.add_argument('--export-id',required=True)
    item.add_argument('--sha256',required=True)
    item.add_argument('--output',required=True)
    workbench = common(commands.add_parser('workbench', help='Bounded instrument banks and existing phrase/context sessions'))
    workbench_actions = workbench.add_subparsers(dest='action', required=True)
    bench_compile = common(workbench_actions.add_parser('compile', help='Materialize ordinary sources/jobs; no submission'))
    bench_compile.add_argument('input', help='Versioned instrument-workbench JSON')
    bench_compile.add_argument('--output', required=True)
    bench_compile.add_argument('--native-bundle', help='Verified existing model pool; no build')
    bench_inspect = common(workbench_actions.add_parser('inspect'))
    bench_inspect.add_argument('directory')
    bench_inspect.add_argument('--cell', help='Verify this cell including planned material')
    bench_inspect.add_argument('--max-bytes', type=int, default=12000)
    bench_diff=common(workbench_actions.add_parser('diff',help='Bounded source diff against the same-scene baseline; no DSP'))
    bench_diff.add_argument('directory')
    bench_diff.add_argument('--cell',required=True)
    bench_diff.add_argument('--max-bytes',type=int,default=12000)
    bench_resume = common(workbench_actions.add_parser('resume', help='Serial existing remote controllers; explicit submission'))
    bench_resume.add_argument('directory')
    bench_resume.add_argument('--cell')
    bench_resume.add_argument('--all', dest='all_cells', action='store_true')
    bench_resume.add_argument('--wait-seconds', type=int, default=0)
    bench_compare = common(workbench_actions.add_parser('compare-plan', help='Pair saved canonical audio; no synthesis'))
    bench_compare.add_argument('directory')
    bench_compare.add_argument('input', help='Existing audition-package JSON')
    bench_compare.add_argument('--cell', required=True)
    bench_compare.add_argument('--max-bytes', type=int, default=32768)
    bench_promote = common(workbench_actions.add_parser('promote', help='Save an attributed patch selection with its three audition chains'))
    bench_promote.add_argument('directory')
    bench_promote.add_argument('--variant', required=True)
    bench_promote.add_argument('--reason', required=True)
    bench_promote.add_argument('--author-kind', choices=('human', 'agent'), default='agent')
    bench_promote.add_argument('--output', required=True)
    bench_promote.add_argument('--feedback',action='append',default=[],help='Current selected-scene feedback; retained in saved selection')
    bench_report = common(workbench_actions.add_parser('bank-report', help='Worker-only finite note-addressed acoustic proxies'))
    bench_report.add_argument('job')
    bench_report.add_argument('--output', required=True)
    circuit = common(commands.add_parser('circuit', help='Circuit contract inspection; no native code or audio'))
    circuit_actions = circuit.add_subparsers(dest='action', required=True)
    circuit_inspect = common(circuit_actions.add_parser('inspect'))
    circuit_inspect.add_argument('instrument', help='Ordinary circuit instrument TOML')
    circuit_inspect.add_argument('--sample-rate', type=int, default=48000)
    circuit_inspect.add_argument('--max-bytes', type=int, default=12000)
    circuit_inspect.add_argument('--source-version', type=int, choices=(17, 18, 19, 20), default=17,
        help='Explicit inspection contract:17 OTA,18 ladder,19 voice,20 physical variation')
    circuit_inspect.add_argument('--project-seed',type=int,help='Explicit source20 component realization seed')
    circuit_inspect.add_argument('--attack-id',help='Exact source20 performed attack anchor for realization')
    native_inspect = common(circuit_actions.add_parser('bundle-inspect', help='Verify native bundle bytes; no load or host-compatibility claim'))
    native_inspect.add_argument('directory')
    native_inspect.add_argument('--id', help='Optional external manifest identity')
    native_inspect.add_argument('--max-bytes', type=int, default=12000)
    native_compose = common(circuit_actions.add_parser('bundle-compose', help='Verify registered bundles and publish a NEW model-set bundle; no native execution'))
    native_compose.add_argument('directories', nargs='+')
    native_compose.add_argument('--output', required=True)
    native_compose.add_argument('--ids', nargs='+', help='Optional external IDs, one per input in the same order')
    native_compose.add_argument('--max-bytes', type=int, default=12000)
    native_select = common(circuit_actions.add_parser('bundle-select', help='Publish an exact verified model subset; no native execution'))
    native_select.add_argument('directory')
    native_select.add_argument('--models', nargs='+', required=True)
    native_select.add_argument('--output', required=True)
    native_select.add_argument('--id', help='Optional external input manifest identity')
    native_select.add_argument('--max-bytes', type=int, default=12000)
    expression = common(commands.add_parser("expression", help="Explicit arrangement expression compiled to source; no DSP"))
    expression_actions = expression.add_subparsers(dest="action", required=True)
    for action in ("inspect", "compile"):
        item = common(expression_actions.add_parser(action))
        item.add_argument("plan", help="Versioned expression-plan JSON")
        item.add_argument("--base", required=True)
        item.add_argument("--detail", choices=("summary", "full"), default="summary")
        if action == "compile":
            item.add_argument("--output", required=True, help="New ordinary source directory")
        else:
            item.add_argument("--max-bytes", type=int, default=12000)
    music = common(commands.add_parser("music", help="Exact musical authoring; no audio or network"))
    music_actions = music.add_subparsers(dest="action", required=True)
    for action in ("compile", "inspect"):
        item = common(music_actions.add_parser(action))
        item.add_argument("recipe")
        item.add_argument("--base", required=True, help="Materialized source palette/base, never executed")
        if action == "compile":
            item.add_argument("--output", required=True, help="New ordinary source directory")
        else:
            item.add_argument("--max-bytes", type=int, default=12000)
    voicelead = common(music_actions.add_parser("voicelead", help="Explicit constrained alternatives; no automatic selection"))
    voicelead.add_argument("input")
    voicelead.add_argument("--max-bytes", type=int, default=12000)
    transform = common(music_actions.add_parser("transform"))
    transform.add_argument("input", help="JSON object containing motif and ordered operations")
    transform.add_argument("--output", required=True, help="New JSON file; never overwrites")
    patches = common(commands.add_parser("patches", help="Bounded verified patch recipes; no audio or network"))
    patch_actions = patches.add_subparsers(dest="action", required=True)
    patch_list = common(patch_actions.add_parser("list"))
    patch_list.add_argument("--family", choices=("expression", "operator", "resonant", "spectral", "granular", "effects"))
    patch_show = common(patch_actions.add_parser("show"))
    patch_show.add_argument("id")
    patch_saved = common(patch_actions.add_parser('inspect-saved', help='Verify a portable explicit workbench selection'))
    patch_saved.add_argument('directory')
    patch_saved.add_argument('--detail',choices=('summary','full'),default='summary')
    sampler = common(commands.add_parser("sampler", help="Multisample plans, owned source staging and source16 inspection"))
    sampler_actions = sampler.add_subparsers(dest="action", required=True)
    sample_plan = common(sampler_actions.add_parser("plan"))
    sample_plan.add_argument("input", help="Versioned sample-map JSON")
    sample_plan.add_argument("--attacks", required=True, help="Versioned full-track sample-selection request")
    sample_plan.add_argument("--max-bytes", type=int, default=12000)
    sample_plan.add_argument("--output", help="New full selection JSON; return a compact byte-bound receipt")
    sampler_inspect = common(sampler_actions.add_parser("inspect", help="Owned source16 asset/attack/loop/release inspection; no DSP"))
    sampler_inspect.add_argument("--track", required=True)
    sampler_inspect.add_argument("--bars")
    sampler_inspect.add_argument("--detail", choices=('summary', 'attacks'), default='summary')
    sampler_inspect.add_argument("--max-bytes", type=int, default=12000)
    sampler_stage = common(sampler_actions.add_parser("stage", help="Attach consumed promoted assets to a NEW unchanged source; no DSP"))
    sampler_stage.add_argument("input", help="Ordinary source referencing already registered asset IDs")
    sampler_stage.add_argument("--assets-from", required=True, help="Existing owned asset pool directory")
    sampler_stage.add_argument("--output", required=True)
    for action in ('capture-plan', 'capture-source'):
        capture = common(sampler_actions.add_parser(action, help="Plan/materialize an isolated owned-instrument capture matrix; no DSP"))
        capture.add_argument("input", help="Versioned sample-capture JSON")
        if action == 'capture-plan':
            capture.add_argument("--max-bytes", type=int, default=12000)
        else:
            capture.add_argument("--output", required=True)
    for action in ('bank-plan', 'bank-build'):
        bank = common(sampler_actions.add_parser(action, help="Derive an owned bank from an exact full capture job (build is worker-only)"))
        bank.add_argument("input", help="Versioned sample-capture JSON")
        bank.add_argument("--job", required=True)
        if action == 'bank-plan':
            bank.add_argument("--max-bytes", type=int, default=12000)
        else:
            bank.add_argument("--output", required=True)
    bank_inspect = common(sampler_actions.add_parser('bank-inspect', help="Verify an owned bank's source/assets/receipts; no DSP"))
    bank_inspect.add_argument('directory')
    bank_inspect.add_argument('--max-bytes', type=int, default=12000)
    for command, summary in (
        ("schema", "List machine-readable source and artifact contracts"),
        ("docs", "Show the quickstart and documentation map"),
        ("doctor", "Report installed dependencies and stereo render readiness"),
        ("lint", "Validate project source without rendering"),
        ("score", "Read the project score without rendering"),
    ):
        command_parser = common(commands.add_parser(command, help=summary))
        if command == "schema":
            command_parser.add_argument("topic", nargs="?",
                                        help="Schema topic from schema --json: source versions1–23, authoring, context, feedback or targets")
    job = common(commands.add_parser("job", help="Durable source snapshots and verified audition stage records"))
    job.add_argument("action", choices=("create", "status", "artifacts", "plan", "export", "import", "work"))
    job.add_argument("directory", help="New job directory for create; existing job otherwise")
    job.add_argument("--output")
    job.add_argument("--job-id")
    job.add_argument("--sha256")
    job.add_argument("--stop-after", choices=("render", "analysis", "audition"))
    job.add_argument("--stop-after-cache", type=int)
    job.add_argument("--stop-after-spatial-cache", type=int)
    job.add_argument("--bars")
    job.add_argument("--solo")
    job.add_argument("--stems", action="store_true")
    job.add_argument("--gain-backend", choices=("streaming", "ffmpeg"), default="streaming")
    job.add_argument("--native-bundle", help="Explicit registered native bundle, consumed by job create only")
    job.add_argument("--spatial-scene", help="Explicit spatial scene and reference receiver for a new job")
    job.add_argument("--hrtf-dataset", help="Pinned HRTF file for an opted-in spatial job; never a reference recording")
    job.add_argument("--retain-raw", action="store_true", help="Export verified raw nodes even after rendering; bounded best effort")
    context = common(commands.add_parser("context", help="Bounded musical working view; no audio"))
    context.add_argument("--bars")
    context.add_argument("--tracks", help="Comma-separated track IDs")
    context.add_argument("--detail", choices=("overview", "notes", "mix"), default="overview")
    context.add_argument("--max-bytes", type=int, default=12000)
    context.add_argument("--cursor")
    context.add_argument("--annotations", help="Optional context.json sidecar")
    source = common(commands.add_parser("source", help="Authoring, context bundles and semantic source differences"))
    source_actions = source.add_subparsers(dest="action", required=True)
    bundle = common(source_actions.add_parser("bundle", help="Export a compact manifest and expanded events separately"))
    bundle.add_argument("--output", required=True)
    bundle.add_argument("--annotations")
    formatting = common(source_actions.add_parser("format", help="Write a semantically equivalent readable source snapshot"))
    formatting.add_argument("--output", required=True)
    formatting.add_argument("--compact-notes", action="store_true", help="Inline literal note tables without changing source semantics")
    source_diff = common(source_actions.add_parser("diff", help="Bounded musical changes between project directories"))
    source_diff.add_argument("before")
    source_diff.add_argument("after")
    source_diff.add_argument("--bars")
    source_diff.add_argument("--tracks")
    source_diff.add_argument("--max-bytes", type=int, default=12000)
    init = common(commands.add_parser("init", help="Start a project from the bundled study"))
    init.add_argument("directory", nargs="?", default=".")
    r = common(commands.add_parser("render", help="Render a stereo mix and optional stems"))
    r.add_argument("--stems", action="store_true")
    r.add_argument("--solo")
    r.add_argument("--bars")
    r.add_argument("--output")
    r.add_argument("--refresh", action="store_true", help="Recompute audio even if cached")
    r.add_argument("--native-bundle", help="Explicit registered native dependency (worker only)")
    r.add_argument("--native-id", help="External native manifest identity")
    r.add_argument("--progress", action="store_true", help="Stream bounded render events to stderr")
    r.add_argument("--gain-backend", choices=("ffmpeg", "streaming"),
                   help="Processor for continuous gain curves; default retains ffmpeg")
    a = common(commands.add_parser("analyze", help="Measure an existing render or audio clip"))
    a.add_argument("clip", nargs="?")
    a.add_argument("--manifest")
    a.add_argument("--targets")
    a.add_argument("--bars")
    audio = common(commands.add_parser("audio", help="Prepare/inspect immutable listener audio; no API calls"))
    audio_actions = audio.add_subparsers(dest="action", required=True)
    prepared = common(audio_actions.add_parser("prepare"))
    prepared.add_argument("clip")
    prepared.add_argument("--output", required=True, help="Immutable preparation directory")
    prepared.add_argument("--target-lufs", type=float, default=-20)
    prepared.add_argument("--peak-ceiling-dbtp", type=float, default=-1)
    prepared.add_argument("--quiet-gain-db", type=float, default=-3)
    inspect = common(audio_actions.add_parser("inspect"))
    inspect.add_argument("directory")
    study = common(commands.add_parser("study", help="Symbolic reference scores and compact compositional context"))
    study_actions = study.add_subparsers(dest="action", required=True)
    imported = common(study_actions.add_parser("import"))
    imported.add_argument("source")
    imported.add_argument("--id", required=True)
    imported.add_argument("--measures", help="Inclusive original measure ordinals, e.g. 121-170")
    imported.add_argument("--provenance", help="Local JSON source attribution/expected SHA256")
    imported.add_argument("--output", required=True, help="New immutable analysis-cache directory")
    for name in ('inspect', 'context'):
        action = common(study_actions.add_parser(name))
        action.add_argument('directory')
    collated = common(study_actions.add_parser('collate'))
    collated.add_argument('directories', nargs='+')
    collated.add_argument('--output', help='Save the derived corpus profile JSON')
    v = common(commands.add_parser("view"))
    v.add_argument("kind")
    v.add_argument("clip", nargs="?")
    v.add_argument("--manifest")
    v.add_argument("--against", help="Second audio file for view diff")
    v.add_argument("--output", required=True)
    listener = common(commands.add_parser("listen"))
    listener.add_argument("clips", nargs="+")
    listener.add_argument("--ask", required=True)
    listener.add_argument("--normalize", action="store_true")
    listener.add_argument("--model", default="gpt-audio-1.5")
    listener.add_argument("--prepared", action="store_true", help="Use one immutable preparation directory; plan by default")
    listener.add_argument("--provider", choices=("openai-chat", "openai-realtime", "gemini"))
    listener.add_argument("--variant", choices=("nominal", "quiet"), default="nominal")
    listening_action = listener.add_mutually_exclusive_group()
    listening_action.add_argument("--plan", action="store_true", help="Inspect prepared input and budget without credentials/network")
    listening_action.add_argument("--execute", action="store_true", help="Explicitly submit one prepared request")
    listener.add_argument("--output", help="New private evidence directory for prepared execution")
    b = common(commands.add_parser("budget"))
    b.add_argument("--authorize-usd", type=float)
    au = common(commands.add_parser("audiometry"))
    au.add_argument("action", choices=("prepare", "run", "report"))
    au.add_argument("--model", default="gpt-audio-1.5")
    sample = common(commands.add_parser("sample"))
    sample.add_argument("action", choices=("import", "mangle", "promote", "audition", "gen", "resample"))
    sample.add_argument("source", nargs="?")
    sample.add_argument("--candidate", action="store_true")
    sample.add_argument("--operations", default="[]", help="JSON array of processing operations")
    sample.add_argument("--bars", help="Own resampling inclusive FIRST-LAST")
    sample.add_argument("--solo", help="Own resampling track ID")
    sample.add_argument("--sample-rate", type=int, default=24000)
    sample.add_argument("--root-frequency-hz", type=float, help="Declared pitch root of own rendered material")
    ref = common(commands.add_parser("ref"))
    ref.add_argument("action", choices=("add", "targets"))
    ref.add_argument("source")
    ref.add_argument("--tempo", type=float, help="Optional known tempo for four-bar density windows")
    ref.add_argument("--beats-per-bar", type=int, default=4)
    ref.add_argument("--no-tonal", action="store_true", help="Skip the constant-Q pitch-class profile")
    ref.add_argument("--output", help="Save a reusable target profile JSON file")
    diff = common(commands.add_parser("diff"))
    diff.add_argument("before")
    diff.add_argument("after")
    diff.add_argument("--revisions", action="store_true", help="Compare local Git source revisions; WORKTREE allowed")
    diff.add_argument("--source-only", action="store_true", help="Compare revision source without rendering")
    diff.add_argument("--bars")
    diff.add_argument("--solo")
    diff.add_argument("--stems", action="store_true")
    diff.add_argument("--image", help="Save an aligned spectral difference PNG/SVG/PDF")
    diff.add_argument("--targets", help="Target intervals or an exported reference profile")
    diff.add_argument("--output", help="Save the comparison JSON report")
    m = common(commands.add_parser("milestone"))
    m.add_argument("action", choices=("record", "critique", "compare", "status"))
    m.add_argument("labels", nargs="*")
    m.add_argument("--protocol", default="experiments/milestone/protocol.json")
    feedback = common(commands.add_parser("feedback", help="Immutable observations bound to canonical job audio; no listening or rendering"))
    feedback_actions = feedback.add_subparsers(dest="action", required=True)
    record = common(feedback_actions.add_parser("record"))
    record.add_argument("input", help="Strict feedback input JSON")
    record.add_argument("--job", required=True)
    record.add_argument("--output", required=True, help="New immutable feedback JSON")
    record.add_argument("--previous", help="Embed a verified prior record as history")
    inspect = common(feedback_actions.add_parser("inspect"))
    inspect.add_argument("input")
    inspect.add_argument("--job", help="Revalidate against the current canonical render")
    inspect.add_argument("--max-bytes", type=int, default=12000)
    ensemble = common(commands.add_parser("ensemble", help="Canonical ensemble reports and source-only inspection"))
    ensemble_actions = ensemble.add_subparsers(dest="action", required=True)
    ensemble_plan = common(ensemble_actions.add_parser("plan"))
    ensemble_plan.add_argument("input", help="Strict ensemble specification JSON")
    ensemble_plan.add_argument("--job", required=True)
    ensemble_plan.add_argument("--max-bytes", type=int, default=12000)
    ensemble_build = common(ensemble_actions.add_parser("build", help="Worker-only canonical audio measurements"))
    ensemble_build.add_argument("input")
    ensemble_build.add_argument("--job", required=True)
    ensemble_build.add_argument("--output", required=True)
    ensemble_inspect = common(ensemble_actions.add_parser("inspect", help="Verified piece/window/channel reports; no DSP"))
    ensemble_inspect.add_argument("input")
    ensemble_inspect.add_argument("--window")
    ensemble_inspect.add_argument("--channel")
    ensemble_inspect.add_argument("--max-bytes", type=int, default=12000)
    production = common(commands.add_parser("production", help="Protected immutable variants over durable audition jobs"))
    production_actions = production.add_subparsers(dest="action", required=True)
    session_create = common(production_actions.add_parser("session-create", help="Link an existing job; no rendering"))
    session_create.add_argument("job")
    session_create.add_argument("--id", required=True)
    session_create.add_argument("--title")
    session_create.add_argument("--remote", help="Optional existing/restored handle for this exact job")
    session_create.add_argument("--output", required=True)
    for action in ("session-adopt", "session-select"):
        item = common(production_actions.add_parser(action))
        item.add_argument("directory")
        item.add_argument("id")
        if action == "session-adopt":
            item.add_argument("--parent", required=True)
    session_inspect = common(production_actions.add_parser("session-inspect", help="Bounded fresh-session context; no submission"))
    session_inspect.add_argument("directory")
    session_inspect.add_argument("--live", action="store_true")
    session_inspect.add_argument("--max-bytes", type=int, default=12000)
    item = common(production_actions.add_parser('session-surround-create', help='Bind surround to a completed registered field; no codecs or submission'))
    item.add_argument('directory')
    item.add_argument('--id',required=True)
    item.add_argument('--field',required=True)
    item.add_argument('--profile',required=True)
    item = common(production_actions.add_parser('session-surround-inspect', help='Inspect surround definitions and selected live source/export binding; no codecs'))
    item.add_argument('directory')
    item.add_argument('--id')
    item.add_argument('--max-bytes',type=int,default=12000)
    item = common(production_actions.add_parser('session-surround-adopt', help='Adopt authenticated consumer surround without encoding or synthesis'))
    item.add_argument('directory')
    item.add_argument('incoming')
    item.add_argument('--id',required=True)
    item.add_argument('--export-id',required=True)
    item = common(production_actions.add_parser('session-surround-handle', help='Save or verify immutable surround handle/context; no submission'))
    item.add_argument('directory')
    item.add_argument('--id',required=True)
    item = common(production_actions.add_parser('session-surround-run', help='Resume consumer surround using its durable typed handle; reuse completed source/field'))
    item.add_argument('directory')
    item.add_argument('--id',required=True)
    item.add_argument('--wait-seconds',type=int,default=0)
    item = common(production_actions.add_parser('surround-work', help='Execute a surround dispatch on an authorized remote worker'))
    item.add_argument('directory')
    item.add_argument('--field-snapshot',required=True)
    item.add_argument('--output',required=True)
    item.add_argument('--work',required=True)
    item = common(production_actions.add_parser('surround-restore', help='Recover a saved surround handle from authenticated source/field and optional consumer attachments; no DSP'))
    item.add_argument('directory')
    item.add_argument('--source-capsule',required=True)
    item.add_argument('--source-sha256',required=True)
    item.add_argument('--snapshot',required=True)
    item.add_argument('--snapshot-id',required=True)
    item.add_argument('--sha256',required=True)
    item.add_argument('--surround-capsule')
    item.add_argument('--export-id')
    item.add_argument('--surround-sha256')
    item.add_argument('--output',required=True)
    for action, help_text in (("processed-source-plan", "Plan genuine processed source outputs and full-history selection bounds; no DSP"),
                              ("processed-source-inspect", "Verify processed track/whole-return bytes and original-clock binding; no DSP")):
        item = common(production_actions.add_parser(action, help=help_text))
        item.add_argument("directory")
        item.add_argument("--max-bytes", type=int, default=65536)
    sequence_plan = common(production_actions.add_parser('processed-sequence-plan', help='Plan original-zero master history over overlapping processed-source jobs; no DSP or submission'))
    sequence_plan.add_argument('--source-job', action='append', required=True)
    sequence_plan.add_argument('--scene', required=True)
    sequence_plan.add_argument('--bars')
    sequence_plan.add_argument('--pose', default='forward')
    sequence_plan.add_argument('--checkpoint-frames', type=int, default=384000)
    sequence_plan.add_argument('--master-profile')
    sequence_plan.add_argument('--consumer-profile', choices=('surround601-stream-v1',))
    sequence_plan.add_argument('--output', help='Retain full intent in a new directory and return its compact summary')
    sequence_plan.add_argument('--max-bytes', type=int, default=1024**2)
    sequence_inspect = common(production_actions.add_parser('processed-sequence-inspect', help='Read compact retained intent metadata without recomputing geometry or querying a provider'))
    sequence_inspect.add_argument('directory')
    sequence_inspect.add_argument('--intent-id')
    sequence_inspect.add_argument('--max-bytes', type=int, default=12000)
    window_work = common(production_actions.add_parser('processed-window-work', help='Remote-only source-window producer using an exact private full-history pool'))
    window_work.add_argument('directory')
    window_work.add_argument('--pool', required=True)
    item = common(production_actions.add_parser('processed-cached-work', help='Remote-only full-history producer with durable granular stage cache'))
    item.add_argument('directory')
    item.add_argument('--pool', required=True)
    item.add_argument('--cache', required=True)
    item = common(production_actions.add_parser('graph-create', help='Capture immutable graph inputs and engine; no provider submission'))
    item.add_argument('directory')
    item.add_argument('--session-id', required=True)
    item.add_argument('--source-job', action='append', default=[])
    item.add_argument('--compiled', action='store_true', help='Compile one authoring/native input into the source/field/master DAG; keep bulk PCM remote')
    item.add_argument('--workers', type=int, help='Compiled DSP child limit, 1–8 (default 8); plus one coordinator')
    item.add_argument('--output', required=True)
    for action in ('graph-inspect', 'graph-run'):
        item = common(production_actions.add_parser(action, help='Inspect or resume the bounded remote graph; audio remains remote'))
        item.add_argument('directory')
        item.add_argument('--handle-id', required=True)
        if action.endswith('inspect'):
            item.add_argument('--live', action='store_true')
        else:
            item.add_argument('--controller-commit', help='Explicit compiled controller repair; preserve the captured music engine and execution')
    item = common(production_actions.add_parser('atmos-request', help='Prepare an official AWS Atmos request offline from a saved 7.1.4 programme'))
    source = item.add_mutually_exclusive_group(required=True)
    source.add_argument('--manifest', help='Saved programme.json metadata, no PCM required')
    source.add_argument('--graph', help='Completed production graph handle directory')
    item.add_argument('--handle-id', help='Required with --graph')
    item.add_argument('--programme-id', required=True)
    item.add_argument('--bucket', required=True, help='Configured balag Atmos scratch bucket')
    item.add_argument('--output', required=True, help='New request JSON file')
    item = common(production_actions.add_parser('master-export-extract', help='Extract a completed Atmos MP4 offline into a new directory'))
    item.add_argument('directory')
    item.add_argument('--handle-id', required=True)
    item.add_argument('--output', required=True)
    item = common(production_actions.add_parser('master-export-create', help='Pin an independent saved-master export; optional first programme upload'))
    item.add_argument('directory', nargs='?')
    item.add_argument('--programme-id', required=True)
    item.add_argument('--atmos-request', help='Experimental saved-master S3/official Atmos request JSON; uses the existing shared AWS ledger; AWS access comes only from the named Modal secret balag-atmos-aws (docs/AWS_ATMOS_SETUP.md)')
    item.add_argument('--output', required=True)
    for action in ('master-export-inspect','master-export-run'):
        item = common(production_actions.add_parser(action, help='Inspect or resume an independently durable master export'))
        item.add_argument('directory')
        item.add_argument('--handle-id', required=True)
        if action.endswith('inspect'):
            item.add_argument('--live', action='store_true')
    for action in ('master-programme-create', 'master-programme-inspect'):
        item = common(production_actions.add_parser(action, help='Publish or authenticate a saved master independently of source/field restoration'))
        item.add_argument('directory')
        if action.endswith('create'):
            item.add_argument('--session-id', required=True)
            item.add_argument('--output', required=True)
        else:
            item.add_argument('--programme-id', required=True)
    item = common(production_actions.add_parser('processed-session-create', help='Register a processed-sequence intent and exact receiver snapshot; no DSP or submission'))
    item.add_argument('directory')
    item.add_argument('--intent-id', required=True)
    item.add_argument('--receiver', required=True)
    item.add_argument('--receiver-profile')
    item.add_argument('--output', required=True)
    for action in ('processed-session-inspect', 'processed-session-work', 'processed-session-adopt'):
        item = common(production_actions.add_parser(action, help='Inspect, serially execute or recover independently bounded processed stages'))
        item.add_argument('directory')
        item.add_argument('--session-id', required=True)
        if action.endswith('inspect'):
            item.add_argument('--verify', action='store_true')
            item.add_argument('--max-bytes', type=int, default=12000)
        elif action.endswith('work'):
            item.add_argument('--pool', required=True)
            item.add_argument('--source-job', action='append', default=[])
            item.add_argument('--max-steps', type=int, default=416)
            item.add_argument('--progress', action='store_true')
        else:
            item.add_argument('--capsule', required=True)
            item.add_argument('--stage', required=True)
            item.add_argument('--artifact-id', required=True)
            item.add_argument('--sha256', required=True)
    item = common(production_actions.add_parser('processed-remote-create', help='Pin a processed session and worker engine in a durable remote handle; no submission'))
    item.add_argument('directory')
    item.add_argument('--session-id', required=True)
    item.add_argument('--output', required=True)
    for action in ('processed-remote-inspect', 'processed-remote-run', 'processed-remote-recover', 'processed-remote-locate'):
        item = common(production_actions.add_parser(action, help='Inspect, submit or recover incremental processed-session stages'))
        item.add_argument('directory')
        item.add_argument('--handle-id', required=True)
        if action.endswith('inspect'):
            item.add_argument('--live', action='store_true')
            item.add_argument('--max-bytes', type=int, default=12000)
        elif action.endswith('run'):
            item.add_argument('--source-job', action='append', default=[])
            item.add_argument('--max-steps', type=int, default=416)
            item.add_argument('--wait-seconds', type=int, default=0)
        elif action.endswith('locate'):
            item.add_argument('--session-directory', required=True)
    for action in ('processed-source-pack','processed-source-unpack'):
        item = common(production_actions.add_parser(action, help='Transfer an explicit processed-source checkpoint, including valid empty pattern text'))
        item.add_argument('directory')
        item.add_argument('--output', required=True)
        if action == 'processed-source-pack':
            item.add_argument('--retain-raw', action='store_true')
            item.add_argument('--max-bytes', type=int, default=512*1024**2)
        else:
            item.add_argument('--job-id', required=True)
            item.add_argument('--sha256', required=True)
    session_field_create = common(production_actions.add_parser("session-field-create", help="Bind a field-sequence definition to a verified session source; no DSP or submission"))
    session_field_create.add_argument("directory")
    session_field_create.add_argument("--id", required=True)
    session_field_create.add_argument("--entry")
    session_field_create.add_argument("--profile", required=True)
    session_field_inspect = common(production_actions.add_parser("session-field-inspect", help="Inspect field definitions and selected live source binding; no submission"))
    session_field_inspect.add_argument("directory")
    session_field_inspect.add_argument("--id")
    session_field_inspect.add_argument("--max-bytes", type=int, default=12000)
    session_field_adopt = common(production_actions.add_parser("session-field-adopt", help="Adopt an authenticated field snapshot into a session; no DSP or encoding"))
    session_field_adopt.add_argument("directory")
    session_field_adopt.add_argument("snapshot")
    session_field_adopt.add_argument("--id", required=True)
    session_field_adopt.add_argument("--snapshot-id", required=True)
    session_field_adopt.add_argument("--sha256", required=True)
    session_field_run = common(production_actions.add_parser("session-field-run", help="Resume one field derivative using its durable typed handle"))
    session_field_run.add_argument("directory")
    session_field_run.add_argument("--id", required=True)
    session_field_run.add_argument("--stop-after-chunks", type=int)
    session_field_run.add_argument("--wait-seconds", type=int, default=0)
    field_work = common(production_actions.add_parser("field-work", help="Execute a field dispatch on an authorized remote worker"))
    field_work.add_argument("directory")
    field_work.add_argument("--source-capsule", required=True)
    field_work.add_argument("--output", required=True)
    field_work.add_argument("--work", required=True)
    field_restore = common(production_actions.add_parser("field-restore", help="Restore a saved field handle using separately authenticated source and field attachments; no DSP"))
    field_restore.add_argument("directory")
    field_restore.add_argument("--source-capsule", required=True)
    field_restore.add_argument("--source-sha256", required=True)
    field_restore.add_argument("--snapshot", required=True)
    field_restore.add_argument("--snapshot-id", required=True)
    field_restore.add_argument("--sha256", required=True)
    field_restore.add_argument("--output", required=True)
    session_resume = common(production_actions.add_parser("session-resume", help="Reuse the existing public remote controller"))
    session_resume.add_argument("directory")
    session_resume.add_argument("--stop-after", choices=("render", "analysis", "audition"))
    session_resume.add_argument("--stop-after-cache", type=int)
    session_resume.add_argument("--stop-after-spatial-cache", type=int,
                                help="Pause after1..20completed receiver checkpoints; no partial blocks are published")
    session_resume.add_argument("--wait-seconds", type=int, default=0)
    session_revise = common(production_actions.add_parser("session-revise"))
    session_revise.add_argument("directory")
    session_revise.add_argument("input", help="Existing protected revision declaration")
    session_revise.add_argument("--candidate", required=True)
    session_revise.add_argument("--feedback", action="append", default=[])
    session_revise.add_argument("--native-bundle")
    session_spatial = session_revise.add_mutually_exclusive_group()
    session_spatial.add_argument("--spatial-scene", help="Explicit replacement scene; default inherits parent geometry")
    session_spatial.add_argument("--drop-spatial", action="store_true", help="Explicitly remove the parent receiver scene")
    session_revise.add_argument("--hrtf-dataset", help="Pinned filter file for an attached scene; inherited from a spatial parent")
    session_compare = common(production_actions.add_parser("session-compare-plan", help="Plan comparison of saved entries; no synthesis"))
    session_compare.add_argument("directory")
    session_compare.add_argument("input", help="Existing audition-package specification")
    session_compare.add_argument("--before")
    session_compare.add_argument("--after")
    session_compare.add_argument("--max-bytes", type=int, default=12000)
    revise = common(production_actions.add_parser("revise"))
    revise.add_argument("input", help="Strict revision declaration JSON")
    revise.add_argument("--parent", required=True, help="Existing immutable audition job")
    revise.add_argument("--candidate", required=True, help="Ordinary source, e.g. output of music compile")
    revise.add_argument("--output", required=True, help="New variant directory containing an ordinary job")
    revise.add_argument("--feedback", action="append", default=[], help="Exact parent-audition feedback packet; repeatable")
    revise.add_argument("--native-bundle", help="Explicit replacement native dependency; otherwise inherit a consumed parent bundle")
    revise_spatial = revise.add_mutually_exclusive_group()
    revise_spatial.add_argument("--spatial-scene", help="Explicit replacement scene; default inherits parent geometry")
    revise_spatial.add_argument("--drop-spatial", action="store_true", help="Explicitly remove the parent receiver scene")
    revise.add_argument("--hrtf-dataset", help="Pinned filter file for an attached scene; inherited from a spatial parent")
    inspect_variant = common(production_actions.add_parser("inspect"))
    inspect_variant.add_argument("directory")
    inspect_variant.add_argument("--parent", help="Revalidate the recorded parent binding")
    inspect_variant.add_argument("--max-bytes", type=int, default=12000)
    for action in ("cache-plan", "seed-cache"):
        cache = common(production_actions.add_parser(action))
        cache.add_argument("input", help="Strict production-cache-plan JSON with explicit worker runtime")
        cache.add_argument("--before", required=True)
        cache.add_argument("--after", required=True)
        if action == "cache-plan":
            cache.add_argument("--max-bytes", type=int, default=12000)
        else:
            cache.add_argument("--plan-id", required=True, help="Exact freshly inspected plan identity")
            cache.add_argument("--output", required=True, help="New seed receipt outside both jobs")
    for action in ("room-cache-plan", "seed-room-cache"):
        room_cache = common(production_actions.add_parser(action, help="Explicit static-room response reuse; no source/ear transfer"))
        room_cache.add_argument("input", help="Room-cache specification with explicit resolved runtime/receiver metadata")
        room_cache.add_argument("--before", required=True)
        room_cache.add_argument("--after", required=True)
        if action == "room-cache-plan":
            room_cache.add_argument("--max-bytes", type=int, default=12000)
        else:
            room_cache.add_argument("--plan-id", required=True)
            room_cache.add_argument("--output", required=True, help="New seed receipt outside both jobs")
    audition = common(production_actions.add_parser("audition"))
    audition.add_argument("job", help="Existing ordinary immutable job")
    audition.add_argument("--output", required=True, help="New durable remote handle directory")
    resume = common(production_actions.add_parser("resume"))
    resume.add_argument("directory", help="Existing durable remote handle")
    resume.add_argument("--stop-after-field-chunks", type=int, help="Pause after0..128new field checkpoints; typed field handles only")
    for item in (audition, resume):
        item.add_argument("--retain-raw", action="store_true")
        item.add_argument("--stop-after", choices=("render", "analysis", "audition"))
        item.add_argument("--stop-after-cache", type=int)
        item.add_argument("--stop-after-spatial-cache", type=int,
                          help="Pause after1..20completed receiver checkpoints; resume with the same saved handle")
        item.add_argument("--wait-seconds", type=int, default=0, help="Bounded wait0..60 for prior app shutdown")
    remote_status = common(production_actions.add_parser("status"))
    remote_status.add_argument("directory", help="Existing durable remote handle")
    remote_status.add_argument("--live", action="store_true", help="Query the exact saved provider app")
    remote_status.add_argument("--max-bytes", type=int, default=12000)
    restore = common(production_actions.add_parser("restore"))
    restore.add_argument("directory", help="Saved remote handle, even if the original job is unavailable")
    restore.add_argument("--checkpoint", required=True)
    restore.add_argument("--sha256", required=True, help="Explicit external checkpoint SHA256")
    restore.add_argument("--output", required=True, help="New relocated session directory")
    for action in ("package-plan", "package"):
        item = common(production_actions.add_parser(action))
        item.add_argument("input", help="Strict audition-package specification JSON")
        item.add_argument("--before", required=True, help="Original canonical job")
        item.add_argument("--after", required=True, help="Revised canonical job")
        if action == "package":
            item.add_argument("--output", required=True, help="New derivative package; worker-only, no synthesis")
        else:
            item.add_argument("--max-bytes", type=int, default=12000)
    package_inspect = common(production_actions.add_parser("package-inspect"))
    package_inspect.add_argument("directory")
    package_inspect.add_argument("--public-only", action="store_true")
    package_inspect.add_argument("--max-bytes", type=int, default=12000)
    package_mp3 = common(production_actions.add_parser('package-mp3', help='Worker-only MP3 derivatives of a saved verified comparison'))
    package_mp3.add_argument('directory')
    package_mp3.add_argument('--output', required=True)
    mp3_inspect = common(production_actions.add_parser('package-mp3-inspect', help='Verify MP3 delivery bytes without DSP'))
    mp3_inspect.add_argument('directory')
    mp3_inspect.add_argument('--max-bytes', type=int, default=12000)
    cache = common(commands.add_parser('cache', help='Inspect compiled render-cache retention; no DSP'))
    cache_actions = cache.add_subparsers(dest='action', required=True)
    cache_plan = common(cache_actions.add_parser('plan', help='Inspect a mounted cache and save its full retention plan outside storage'))
    cache_plan.add_argument('directory')
    cache_plan.add_argument('--output', required=True)
    return p


def dispatch(args):
    if args.command == 'cache':
        from . import render_cache_retention as retention
        from .render_calls import save
        root, output = Path(args.directory).resolve(), Path(args.output).resolve()
        if output.is_relative_to(root):
            raise BalagError('Retention plan output must be outside the inspected storage.')
        value = retention.plan(root)
        save(output, value)
        return retention.summary(value)
    if args.command == 'spatial':
        if args.action in ('master-plan', 'master-render'):
            options = dict(output_frames=args.frames, predecessor=args.predecessor, predecessor_id=args.predecessor_id)
            if args.action == 'master-plan':
                from .spatial_master_stage import plan
                return plan(args.directory, args.profile, **options)
            from .spatial_master_stage_render import render
            return render(args.directory, args.profile, args.output, **options)
        if args.action == 'master-inspect':
            from .spatial_master_stage import inspect_export
            return inspect_export(args.directory, max_bytes=args.max_bytes)
        if args.action == 'master-pack':
            from .spatial_master_transport import export_capsule
            return export_capsule(args.directory, args.output)
        if args.action == 'master-unpack':
            from .spatial_master_transport import import_capsule
            return import_capsule(args.archive, args.output, expected_export_id=args.export_id, expected_sha256=args.sha256)
        if args.action == 'master-receiver-plan':
            from .spatial_master_receiver import plan
            return plan(args.directory,args.receiver,args.profile)
        if args.action == 'master-receiver-render':
            from .spatial_master_receiver_render import render
            return render(args.directory,args.receiver,args.output,profile=args.profile)
        if args.action == 'master-receiver-inspect':
            from .spatial_master_receiver import inspect_export
            return inspect_export(args.directory,max_bytes=args.max_bytes)
        if args.action == 'master-receiver-pack':
            from .spatial_master_receiver_transport import export_capsule
            return export_capsule(args.directory,args.output)
        if args.action == 'master-receiver-unpack':
            from .spatial_master_receiver_transport import import_capsule
            return import_capsule(args.archive,args.output,expected_export_id=args.export_id,expected_sha256=args.sha256)
        if args.action in ('adm-plan','adm-export','adm-inspect'):
            from .spatial_adm_export import plan,render,inspect_export
            if args.action == 'adm-plan':
                return plan(args.directory,args.profile)
            if args.action == 'adm-export':
                return render(args.directory,args.profile,args.output)
            return inspect_export(args.directory)
        if args.action == 'adm-pack':
            from .spatial_adm_transport import export_capsule
            return export_capsule(args.directory,args.output)
        if args.action == 'adm-unpack':
            from .spatial_adm_transport import import_capsule
            return import_capsule(args.archive,args.output,expected_export_id=args.export_id,expected_sha256=args.sha256)
        if args.action == 'surround-plan':
            from .spatial_surround import plan
            return plan(args.directory,args.profile)
        if args.action == 'surround-export':
            from .spatial_surround_render import render
            return render(args.directory,args.profile,args.output)
        if args.action == 'surround-inspect':
            from .spatial_surround_export import inspect_export
            return inspect_export(args.directory)
        if args.action == 'surround-pack':
            from .spatial_surround_transport import export_capsule
            return export_capsule(args.directory,args.output)
        if args.action == 'surround-unpack':
            from .spatial_surround_transport import import_capsule
            return import_capsule(args.archive,args.output,expected_export_id=args.export_id,expected_sha256=args.sha256)
        if args.action in ('speaker-plan','speaker-export','speaker-inspect'):
            from .spatial_speaker_delivery import plan,render,inspect_export
            if args.action == 'speaker-plan':
                return plan(args.directory,args.profile)
            if args.action == 'speaker-export':
                return render(args.directory,args.profile,args.output)
            return inspect_export(args.directory)
        if args.action == 'speaker-pack':
            from .spatial_speaker_transport import export_capsule
            return export_capsule(args.directory,args.output)
        if args.action == 'speaker-unpack':
            from .spatial_speaker_transport import import_capsule
            return import_capsule(args.archive,args.output,expected_export_id=args.export_id,expected_sha256=args.sha256)
        if args.action == 'field-plan':
            from .spatial_field import plan
            return plan(args.directory, args.profile, max_bytes=args.max_bytes)
        if args.action == 'field-stream-plan':
            from .spatial_field_stream import plan
            return plan(args.directory, args.profile, max_bytes=args.max_bytes)
        if args.action == 'processed-receiver-create':
            from .spatial_processed_field import snapshot_receiver
            return snapshot_receiver(args.output, dataset_path=args.dataset)
        if args.action == 'ensemble-inspect':
            from .spatial_ensemble_scene import inspect
            return inspect(args.scene,detail=args.detail,max_bytes=args.max_bytes)
        if args.action == 'processed-field-plan':
            from .spatial_processed_field import plan
            return plan(args.directory, args.scene, args.profile, args.receiver, max_bytes=args.max_bytes)
        if args.action == 'processed-field-render':
            from .spatial_field_stream_render import render_processed
            return render_processed(args.directory, args.scene, args.profile, args.receiver, args.output)
        if args.action == 'processed-field-inspect':
            from .spatial_field_stream_export import inspect_export, read_export
            if read_export(args.directory)[0]['contract'] != 'spatial-processed-field-export-v1':
                raise BalagError('Processed field inspection requires its explicit export family.')
            return inspect_export(args.directory, max_bytes=args.max_bytes)
        if args.action == 'processed-field-pack':
            from .spatial_field_transport import export_capsule
            return export_capsule(args.directory, args.output, profile_version=3)
        if args.action == 'processed-field-unpack':
            from .spatial_field_transport import import_capsule
            return import_capsule(args.directory, args.output, expected_export_id=args.export_id,
                                  expected_sha256=args.sha256, profile_version=3)
        if args.action == 'field-sequence-plan':
            from .spatial_field_sequence import plan
            return plan(args.directory, args.profile, max_bytes=args.max_bytes)
        if args.action == 'field-sequence-cache-init':
            from .spatial_field_sequence_cache import create
            return create(args.directory,args.profile,args.output)
        if args.action == 'field-sequence-cache-inspect':
            from .spatial_field_sequence_cache import inspect_cache
            return inspect_cache(args.directory)
        if args.action == 'field-sequence-cache-adopt':
            from .spatial_field_sequence_cache import adopt
            return adopt(args.directory,args.index,args.chunk)
        if args.action == 'field-sequence-render':
            from .spatial_field_sequence_render import render
            return render(args.directory,args.profile,args.cache,stop_after_chunks=args.stop_after_chunks)
        if args.action == 'field-sequence-export':
            from .spatial_field_sequence_render import export
            return export(args.directory,args.profile,args.cache,args.output,stop_after_chunks=args.stop_after_chunks)
        if args.action == 'field-sequence-inspect':
            from .spatial_field_sequence_export import inspect_export
            return inspect_export(args.directory)
        if args.action == 'field-sequence-pack':
            from .spatial_field_sequence_transport import freeze
            return freeze(args.directory,args.output,kind=args.kind)
        if args.action == 'field-sequence-unpack':
            from .spatial_field_sequence_transport import restore
            return restore(args.directory,args.output,expected_snapshot_id=args.snapshot_id,expected_sha256=args.sha256)
        if args.action == 'field-stream-export':
            from .spatial_field_stream_render import render
            return render(args.directory, args.profile, args.output)
        if args.action == 'field-stream-inspect':
            from .spatial_field_stream_export import inspect_export
            return inspect_export(args.directory, detail=args.detail, max_bytes=args.max_bytes)
        if args.action == 'field-stream-pack':
            from .spatial_field_transport import export_capsule
            return export_capsule(args.directory, args.output, profile_version=2)
        if args.action == 'field-stream-unpack':
            from .spatial_field_transport import import_capsule
            return import_capsule(args.archive, args.output, expected_export_id=args.export_id,
                                  expected_sha256=args.sha256, profile_version=2)
        if args.action == 'field-export':
            from .spatial_field_render import render
            return render(args.directory, args.profile, args.output)
        if args.action == 'field-inspect':
            from .spatial_field_export import inspect_export
            return inspect_export(args.directory, detail=args.detail, max_bytes=args.max_bytes)
        if args.action == 'field-pack':
            from .spatial_field_transport import export_capsule
            return export_capsule(args.directory, args.output)
        if args.action == 'field-unpack':
            from .spatial_field_transport import import_capsule
            return import_capsule(args.archive, args.output, expected_export_id=args.export_id, expected_sha256=args.sha256)
        if args.action == 'job-plan':
            from . import jobs
            from .job_spatial import plan
            with jobs._locked(args.directory) as root:
                return plan(root, jobs._request(root), max_bytes=args.max_bytes)
        if args.action == 'response-inspect':
            from .spatial_room_report import inspect_response
            return inspect_response(args.receipt, max_bytes=args.max_bytes)
        if args.action in ('response-rebind-plan', 'response-rebind'):
            from .bounded_io import read_json
            from .spatial_room_rebind import plan, rebind
            options = {'expected_runtime': read_json(args.runtime, 8192),
                       'expected_filter_metadata': read_json(args.filter_metadata, 128 * 1024) if args.filter_metadata else None}
            positional = (args.receipt, args.origin_scene, args.scene, args.source, args.pose)
            if args.action == 'response-rebind':
                return rebind(*positional, args.output, expected_plan_id=args.plan_id, **options)
            return plan(*positional, **options)
        if args.action in ('metrics', 'assess'):
            from .spatial_reports import cli_report
            return cli_report(args.action, [args.receipt] if args.action == 'metrics' else args.receipts,
                              targets=getattr(args, 'targets', None), scope=getattr(args, 'scope', 'mix'), max_bytes=args.max_bytes)
        from .spatial_scene import inspect
        from .bounded_io import read_json
        from .spatial_scene import MAX_DOCUMENT
        scene = read_json(Path(args.scene), MAX_DOCUMENT)
        if isinstance(scene, dict) and scene.get('schema_version') == 2:
            from .spatial_objects import inspect
        elif isinstance(scene, dict) and scene.get('schema_version') == 3:
            from .spatial_trajectory import inspect
        elif isinstance(scene, dict) and scene.get('schema_version') == 4:
            from .spatial_room_scene import inspect
        elif isinstance(scene, dict) and scene.get('schema_version') == 5:
            from .spatial_production_scene import inspect
        elif isinstance(scene, dict) and scene.get('schema_version') == 6:
            from .spatial_projection_scene import inspect
        elif isinstance(scene, dict) and scene.get('schema_version') == 7:
            from .spatial_processed_scene import inspect
        return inspect(scene, detail=args.detail, max_bytes=args.max_bytes)
    if args.command == 'circuit':
        if args.action == 'bundle-inspect':
            from .circuit_native2 import inspect
            return inspect(args.directory, expected_id=args.id, max_bytes=args.max_bytes)
        if args.action == 'bundle-compose':
            from .circuit_native2 import compose
            return compose(args.directories, args.output, expected_ids=args.ids, max_bytes=args.max_bytes)
        if args.action == 'bundle-select':
            from .circuit_native2 import select
            return select(args.directory, args.models, args.output, expected_id=args.id,
                          max_bytes=args.max_bytes)
        if args.source_version == 20:
            from .circuit20 import inspect
            return inspect(args.instrument,sample_rate=args.sample_rate,max_bytes=args.max_bytes,
                project_seed=args.project_seed,attack_id=args.attack_id)
        if args.project_seed is not None or args.attack_id is not None:
            raise BalagError('Component realization requires explicit source-version20')
        if args.source_version == 19:
            from .circuit19 import inspect
        elif args.source_version == 18:
            from .circuit18 import inspect
        else:
            from .circuit17 import inspect
        return inspect(args.instrument, sample_rate=args.sample_rate, max_bytes=args.max_bytes)
    root = Path(getattr(args, "project", ".")).resolve()
    if args.command == 'sampler':
        if args.action in ('bank-plan', 'bank-build', 'bank-inspect'):
            from . import sample_bank
            from .bounded_io import read_json
            if args.action == 'bank-inspect':
                return sample_bank.inspect(args.directory, max_bytes=args.max_bytes)
            spec = read_json(args.input, 128 * 1024)
            if args.action == 'bank-build':
                return sample_bank.build(args.job, spec, args.output)
            return sample_bank.plan(args.job, spec, max_bytes=args.max_bytes)
        if args.action in ('capture-plan', 'capture-source'):
            from .sampler_capture import plan, materialize
            from .bounded_io import read_json
            spec = read_json(args.input, 128 * 1024)
            if args.action == 'capture-source':
                return materialize(root, spec, args.output)
            from .jobs import _json
            record = plan(load(root), spec)[1]
            if type(args.max_bytes) is not int or not 1024 <= args.max_bytes <= 131072 or len(_json(record)) > args.max_bytes:
                raise BalagError('Capture-plan needs a sufficient1024..131072byte budget; reduce the matrix or request more bytes.')
            return record
        if args.action == 'stage':
            from .sample_stage import stage
            return stage(args.input, args.assets_from, args.output)
        if args.action == 'inspect':
            from .sampler16 import inspect
            return inspect(load(root), args.track, bars=args.bars, detail=args.detail, max_bytes=args.max_bytes)
        from .sample_map import plan
        from .bounded_io import read_json
        return plan(read_json(args.input, 128 * 1024), read_json(args.attacks, 1024 * 1024),
                    max_bytes=args.max_bytes, output=args.output)
    if args.command == "ensemble":
        from . import ensemble
        from .bounded_io import read_json
        if args.action == 'inspect':
            from .ensemble_report import inspect
            return inspect(args.input, window=args.window, channel=args.channel, max_bytes=args.max_bytes)
        if args.action == 'build':
            from .ensemble_report import build
            return build(args.job, read_json(args.input, ensemble.MAX_INPUT), args.output)
        return ensemble.plan(args.job, read_json(args.input, ensemble.MAX_INPUT), max_bytes=args.max_bytes)
    if args.command == 'workbench':
        from . import workbench
        from .bounded_io import read_json
        if args.action == 'bank-report':
            from .instrument_report import build
            return build(args.job, args.output)
        if args.action == 'compile':
            return workbench.compile_project(root, read_json(args.input, workbench.MAX_SPEC), args.output,
                                             native_bundle=args.native_bundle)
        if args.action == 'inspect':
            return workbench.inspect(args.directory, cell=args.cell, max_bytes=args.max_bytes)
        if args.action == 'resume':
            return workbench.resume(args.directory, cell=args.cell, all_cells=args.all_cells,
                                    wait_seconds=args.wait_seconds)
        if args.action == 'diff':
            return workbench.source_diff(args.directory,args.cell,max_bytes=args.max_bytes)
        if args.action == 'promote':
            from .patch_catalog import saved_summary
            return saved_summary(workbench.promote(args.directory, args.variant, args.output,
                                      reason=args.reason, author_kind=args.author_kind,
                                      feedback_paths=args.feedback))
        return workbench.comparison_plan(args.directory, args.cell,
            read_json(args.input, workbench.MAX_SPEC), max_bytes=args.max_bytes)
    if args.command == "production":
        if args.action in ("atmos-request", "master-export-extract", "master-export-create",
                           "master-export-run", "master-export-inspect"):
            # The worker closure is pinned to a Git checkout, outside the Python wheel.
            checkout = Path(__file__).resolve().parents[2]
            if (not (checkout / "scripts/programme_atmos_upload.py").is_file()
                    and args.action in ("atmos-request", "master-export-extract", "master-export-create",
                                        "master-export-run")):
                raise BalagError("Saved-master delivery requires the balag Git checkout. "
                                 "Run uv run python -m balag.cli there. See docs/AWS_ATMOS_SETUP.md.")
            if str(checkout) not in sys.path:
                sys.path.insert(0, str(checkout))
        if args.action == "atmos-request":
            from .production_programme_remote import plan_atmos
            return plan_atmos(args.output, programme_id=args.programme_id, bucket=args.bucket,
                              manifest=args.manifest, graph=args.graph, handle_id=args.handle_id)
        if args.action == "master-export-extract":
            from .production_programme_remote import extract_atmos
            return extract_atmos(args.directory, args.output, expected_id=args.handle_id)
        if args.action.startswith('graph-'):
            from . import production_graph_remote as remote
            if args.action.endswith('create'):
                return remote.create(args.directory, args.output, expected_session_id=args.session_id,
                                     source_jobs=args.source_job, compiled=args.compiled, workers=args.workers)
            if args.action.endswith('inspect'):
                return remote.inspect(args.directory, expected_id=args.handle_id, live=args.live)
            return remote.run(args.directory, expected_id=args.handle_id, controller_commit=args.controller_commit)
        if args.action.startswith('master-export-'):
            from . import production_programme_remote as remote
            if args.action.endswith('create'):
                from .bounded_io import read_json
                return remote.create(args.directory, args.output, expected_programme_id=args.programme_id,
                                     atmos_request=None if args.atmos_request is None else read_json(args.atmos_request, 256*1024))
            if args.action.endswith('inspect'):
                return remote.inspect(args.directory, expected_id=args.handle_id, live=args.live)
            return remote.run(args.directory, expected_id=args.handle_id)
        if args.action.startswith('master-programme-'):
            from . import master_programme
            if args.action.endswith('create'):
                return master_programme.create(args.directory, args.output, expected_session_id=args.session_id)
            return master_programme.inspect(args.directory, expected_id=args.programme_id)
        if args.action.startswith('processed-remote-'):
            from . import production_processed_remote as remote
            if args.action.endswith('create'):
                return remote.create(args.directory, args.output, expected_session_id=args.session_id)
            if args.action.endswith('inspect'):
                return remote.inspect(args.directory, expected_id=args.handle_id, live=args.live, max_bytes=args.max_bytes)
            if args.action.endswith('run'):
                return remote.run(args.directory, expected_id=args.handle_id, source_jobs=args.source_job,
                    max_steps=args.max_steps, wait_seconds=args.wait_seconds)
            if args.action.endswith('locate'):
                return remote.locate(args.directory, args.session_directory, expected_id=args.handle_id)
            return remote.recover(args.directory, expected_id=args.handle_id)
        if args.action.startswith('processed-session-'):
            from . import spatial_processed_session as session
            if args.action.endswith('create'):
                return session.create(args.directory, args.receiver, args.output,
                    expected_intent_id=args.intent_id, receiver_profile=args.receiver_profile)
            if args.action.endswith('inspect'):
                return session.inspect(args.directory, expected_id=args.session_id,
                    verify=args.verify, max_bytes=args.max_bytes)
            if args.action.endswith('work'):
                from contextlib import nullcontext
                from .progress import observe
                def session_progress(event, cache_path):
                    print('BALAG_PROGRESS='+json.dumps(event), flush=True)
                with observe(session_progress) if args.progress else nullcontext():
                    return session.work(args.directory, expected_id=args.session_id, pool=args.pool,
                        source_jobs=args.source_job, max_steps=args.max_steps)
            return session.adopt(args.directory, args.capsule, expected_id=args.session_id,
                stage=args.stage, expected_artifact_id=args.artifact_id, expected_sha256=args.sha256)
        if args.action == 'processed-window-work':
            from .processed_window_worker import execute
            return execute(args.directory,args.pool)
        if args.action == 'processed-cached-work':
            from .processed_cached_worker import execute
            return execute(args.directory,args.pool,args.cache)
        if args.action == 'processed-sequence-plan':
            from .spatial_processed_sequence import plan,save
            value = plan(args.source_job,args.scene,bars=args.bars,pose_id=args.pose,
                        checkpoint_frames=args.checkpoint_frames,master_profile=args.master_profile,
                        consumer_profile=args.consumer_profile,max_bytes=args.max_bytes)
            return value if args.output is None else save(value,args.output)
        if args.action == 'processed-sequence-inspect':
            from .spatial_processed_sequence import inspect
            return inspect(args.directory,expected_id=args.intent_id,max_bytes=args.max_bytes)
        if args.action in ('processed-source-pack','processed-source-unpack'):
            from . import processed_source_transport as transport
            if args.action == 'processed-source-pack':
                return transport.export_job(args.directory,args.output,retain_raw=args.retain_raw,max_bytes=args.max_bytes)
            return transport.import_job(args.directory,args.output,expected_job_id=args.job_id,expected_sha256=args.sha256)
        if args.action in ("processed-source-plan", "processed-source-inspect"):
            from . import processed_source
            method = processed_source.plan if args.action.endswith("-plan") else processed_source.inspect
            return method(args.directory, max_bytes=args.max_bytes)
        if args.action == 'surround-work':
            from .surround_execution import execute
            return execute(args.directory,args.field_snapshot,args.output,args.work)
        if args.action == 'surround-restore':
            from .production_surround_restore import restore
            return restore(args.directory,args.source_capsule,args.source_sha256,args.snapshot,args.snapshot_id,args.sha256,args.output,
                           surround_capsule=args.surround_capsule,export_id=args.export_id,surround_sha256=args.surround_sha256)
        if args.action == "field-restore":
            from .production_field_restore import restore
            return restore(args.directory, args.source_capsule, args.source_sha256, args.snapshot, args.snapshot_id, args.sha256, args.output)
        if args.action == "field-work":
            from .field_execution import execute
            return execute(args.directory, args.source_capsule, args.output, args.work)
        if args.action.startswith("session-"):
            from . import production_session
            if args.action == 'session-surround-create':
                from .production_surround import create
                return create(args.directory,args.profile,id=args.id,field=args.field)
            if args.action == 'session-surround-handle':
                from .production_surround_remote import attach
                return attach(args.directory,id=args.id)
            if args.action == 'session-surround-run':
                from .production_surround_dispatch import run_session
                return run_session(args.directory,id=args.id,wait_seconds=args.wait_seconds)
            if args.action == 'session-surround-inspect':
                from .production_surround import inspect
                return inspect(args.directory,id=args.id,max_bytes=args.max_bytes)
            if args.action == 'session-surround-adopt':
                from .production_surround import adopt
                return adopt(args.directory,args.incoming,id=args.id,export_id=args.export_id)
            if args.action == "session-field-create":
                from .production_fields import create
                return create(args.directory, args.profile, id=args.id, entry=args.entry)
            if args.action == "session-field-run":
                from .production_field_remote import run_session
                return run_session(args.directory, id=args.id, stop_after_chunks=args.stop_after_chunks, wait_seconds=args.wait_seconds)
            if args.action == "session-field-inspect":
                from .production_fields import inspect
                return inspect(args.directory, id=args.id, max_bytes=args.max_bytes)
            if args.action == "session-field-adopt":
                from .production_field_adoption import adopt
                return adopt(args.directory, args.snapshot, id=args.id, snapshot_id=args.snapshot_id, sha256=args.sha256)
            if args.action == "session-create":
                return production_session.create(args.job, args.output, id=args.id,
                                                  title=args.title, remote=args.remote)
            if args.action == "session-inspect":
                return production_session.inspect(args.directory, live=args.live, max_bytes=args.max_bytes)
            if args.action == "session-adopt":
                return production_session.adopt(args.directory, args.id, parent=args.parent)
            if args.action == "session-select":
                return production_session.select(args.directory, args.id)
            if args.action == "session-resume":
                return production_session.resume(args.directory, stop_after=args.stop_after,
                                                 stop_after_cache=args.stop_after_cache,
                                                 stop_after_spatial_cache=args.stop_after_spatial_cache,
                                                 wait_seconds=args.wait_seconds)
            from .bounded_io import read_json
            value = read_json(args.input, production_session.MAX_BYTES)
            if args.action == "session-revise":
                return production_session.revise(args.directory, args.candidate, value,
                                                  feedback_paths=args.feedback,
                                                  native_bundle=args.native_bundle,
                                                  spatial_scene=args.spatial_scene, drop_spatial=args.drop_spatial,
                                                  hrtf_dataset=args.hrtf_dataset)
            return production_session.comparison_plan(args.directory, value, before=args.before,
                                                       after=args.after, max_bytes=args.max_bytes)
        if args.action in ("cache-plan", "seed-cache"):
            from . import production_cache
            from .bounded_io import read_json
            spec = read_json(args.input, production_cache.MAX_INPUT)
            if args.action == "cache-plan":
                return production_cache.plan(args.before, args.after, spec, max_bytes=args.max_bytes)
            return production_cache.seed(args.before, args.after, spec, args.plan_id, args.output)
        if args.action in ("room-cache-plan", "seed-room-cache"):
            from . import production_room_cache
            from .bounded_io import read_json
            spec = read_json(args.input, production_room_cache.MAX_BYTES)
            if args.action == "room-cache-plan":
                return production_room_cache.plan(args.before, args.after, spec, max_bytes=args.max_bytes)
            return production_room_cache.seed(args.before, args.after, spec, args.plan_id, args.output)
        if args.action in ("audition", "resume", "status", "restore"):
            from . import production_remote
            if args.action == "restore":
                return production_remote.restore(args.directory, args.checkpoint, args.sha256, args.output)
            if args.action == "status":
                return production_remote.inspect(args.directory, live=args.live, max_bytes=args.max_bytes)
            options = {"stop_after": args.stop_after, "stop_after_cache": args.stop_after_cache,
                       "stop_after_spatial_cache": args.stop_after_spatial_cache,
                       "wait_seconds": args.wait_seconds, "retain_raw": args.retain_raw}
            if args.action == "audition":
                return production_remote.create(args.job, args.output, **options)
            return production_remote.resume(args.directory, stop_after_field_chunks=args.stop_after_field_chunks, **options)
        if args.action.startswith("package"):
            if args.action in ('package-mp3','package-mp3-inspect'):
                from . import audition_delivery
                if args.action == 'package-mp3':
                    return audition_delivery.build(args.directory,args.output)
                return audition_delivery.inspect(args.directory,max_bytes=args.max_bytes)
            from . import audition_package
            if args.action == "package-inspect":
                return audition_package.inspect(args.directory, max_bytes=args.max_bytes, public_only=args.public_only)
            from .bounded_io import read_json
            value = read_json(args.input, audition_package.MAX_METADATA)
            if args.action == "package-plan":
                return audition_package.plan(args.before, args.after, value, max_bytes=args.max_bytes)
            return audition_package.package(args.before, args.after, value, args.output)
        from . import production
        if args.action == "revise":
            from .bounded_io import read_json
            return production.revise(args.parent, args.candidate, read_json(args.input, production.MAX_BYTES),
                                     args.output, feedback_paths=args.feedback, native_bundle=args.native_bundle,
                                     spatial_scene=args.spatial_scene, drop_spatial=args.drop_spatial,
                                     hrtf_dataset=args.hrtf_dataset)
        return production.inspect(args.directory, parent=args.parent, max_bytes=args.max_bytes)
    if args.command == "feedback":
        from . import feedback
        if args.action == "record":
            from .bounded_io import read_json
            return feedback.record(args.job, read_json(args.input, feedback.MAX_BYTES), args.output,
                                   previous=args.previous)
        return feedback.inspect(args.input, job=args.job, max_bytes=args.max_bytes)
    if args.command == "expression":
        from . import arrangement_expression
        plan = arrangement_expression.read_plan(args.plan)
        if args.action == "compile":
            return arrangement_expression.compile_project(plan, args.base, args.output)
        return arrangement_expression.inspect(plan, args.base, args.max_bytes, args.detail)
    if args.command == "music":
        if args.action == "voicelead":
            from .music_io import voicelead_file
            return voicelead_file(args.input, args.max_bytes)
        from .music_compile import read_recipe, compile_music, inspect_music
        if args.action == "compile":
            receipt = compile_music(read_recipe(args.recipe), args.base, args.output)
            return {key: receipt[key] for key in ("version", "compile_id", "recipe_id", "source_id",
                                                   "composition_id", "notes", "protected_events", "scope")} | {
                "output": str(Path(args.output).absolute()),
                "receipt": str(Path(args.output).absolute() / "music-compile.json")}
        if args.action == "inspect":
            return inspect_music(read_recipe(args.recipe), args.base, args.max_bytes)
        from .music_io import transform_file
        return transform_file(args.input, args.output)
    if args.command == "patches":
        from . import patch_catalog
        if args.action == 'inspect-saved':
            selected=patch_catalog.inspect_saved(args.directory)
            return patch_catalog.saved_summary(selected) if args.detail=='summary' else selected
        return patch_catalog.summaries(family=args.family) if args.action == "list" else patch_catalog.inspect(args.id)
    if args.command == "job":
        from . import jobs
        if args.action != "create" and (args.bars is not None or args.solo is not None or args.stems or args.gain_backend != "streaming" or args.native_bundle is not None):
            raise BalagError("Selection flags belong to job create; existing requests are immutable.")
        if (args.stop_after is not None or args.stop_after_cache is not None) and args.action != "work":
            raise BalagError("--stop-after belongs to job work.")
        if args.action == "export":
            from .job_transport import export_job
            if not args.output:
                raise BalagError("job export needs --output NEW_ARCHIVE.")
            return export_job(args.directory, args.output, retain_raw=args.retain_raw)
        if args.action == "resample":
            if args.root_frequency_hz is None:
                raise BalagError("Own resampling requires --root-frequency-hz.")
            from .resampling import resample
            return resample(Path(args.source).resolve(), root, bars=args.bars, solo=args.solo,
                            sample_rate=args.sample_rate, root_frequency_hz=args.root_frequency_hz)
        if args.action == "import":
            from .job_transport import import_job
            if not args.output or not args.job_id or not args.sha256:
                raise BalagError("job import needs --output NEW_DIRECTORY, --job-id and --sha256.")
            return import_job(args.directory, args.output, expected_job_id=args.job_id,
                              expected_sha256=args.sha256)
        if args.action == "work":
            from .job_worker import execute
            return execute(args.directory, stop_after=args.stop_after, stop_after_cache=args.stop_after_cache,
                           stop_after_spatial_cache=args.stop_after_spatial_cache)
        if args.action == "create":
            return jobs.create_job(root, args.directory, bars=args.bars, solo=args.solo,
                                   stems=args.stems, gain_backend=args.gain_backend, native_bundle=args.native_bundle,
                                   spatial_scene=args.spatial_scene, hrtf_dataset=args.hrtf_dataset)
        if args.bars is not None or args.solo is not None or args.stems or args.spatial_scene or args.hrtf_dataset:
            raise BalagError("Selection flags belong to job create; existing requests are immutable.")
        return {"status": jobs.status, "artifacts": jobs.artifacts,
                "plan": jobs.execution_plan}[args.action](args.directory)
    if args.command == 'study':
        from . import score_study
        from .bounded_io import read_json
        if args.action == 'import':
            measures = None
            if args.measures:
                import re
                if not re.fullmatch(r'[1-9][0-9]*-[1-9][0-9]*', args.measures):
                    raise BalagError('Use inclusive original measure ordinals such as --measures 121-170.')
                measures = tuple(map(int, args.measures.split('-')))
            return score_study.import_study(args.source, args.output, source_id=args.id,
                measures=measures, provenance=read_json(args.provenance) if args.provenance else None)
        if args.action == 'inspect':
            return score_study.inspect_study(args.directory)
        if args.action == 'context':
            snapshot = score_study.load_study(args.directory)
            return {'study_id': snapshot['receipt']['study_id'], 'format': score_study.VERSION,
                    'text': snapshot['context']}
        return save_report(score_study.collate_studies(args.directories), args.output)
    if args.command == "audio":
        from .preparation import inspect_preparation, prepare_audio
        if args.action == "inspect":
            return inspect_preparation(args.directory)
        return prepare_audio(args.clip, args.output, target_lufs=args.target_lufs,
                             peak_ceiling_dbtp=args.peak_ceiling_dbtp,
                             quiet_gain_db=args.quiet_gain_db, project_root=root)
    if args.command == "budget":
        from .listeners import authorize_budget, budget_status
        return (authorize_budget(args.authorize_usd) if args.authorize_usd is not None
                else budget_status())
    if args.command == "listen":
        if args.prepared:
            from . import listener_service
            if len(args.clips) != 1 or args.normalize or args.model != 'gpt-audio-1.5':
                raise BalagError('Prepared listening uses one preparation directory and --provider; normalization/model overrides are refused.')
            if args.execute:
                if not args.output:
                    raise BalagError('Prepared execution requires --output with a new private evidence directory.')
                return listener_service.execute(args.clips[0], args.ask, args.output,
                                                provider=args.provider or 'openai-chat', variant=args.variant)
            if args.output:
                raise BalagError('--output is for explicit prepared execution; planning writes no files.')
            return listener_service.build_plan(args.clips[0], args.ask,
                provider=args.provider or 'openai-chat', variant=args.variant)[0]
        if args.provider or args.plan or args.execute or args.output or args.variant != 'nominal':
            raise BalagError('Use --prepared for provider selection, planning and immutable evidence output.')
        from .listeners import OpenAIAudio
        return OpenAIAudio(args.model).listen([Path(p) for p in args.clips], args.ask,
                                               normalize=args.normalize)
    if args.command == "audiometry":
        from . import audiometry
        directory = root / ".balag-cache/audiometry" / args.model
        if args.action == "run":
            return audiometry.run(directory, model=args.model)
        return getattr(audiometry, args.action)(directory)
    if args.command == "sample":
        from . import assets
        if args.action == "gen":
            raise BalagError("No sample-generation provider configured or paid generation authorized. "
                             "Import local candidates with sample import --candidate.")
        if not args.source:
            raise BalagError("This sample action requires a file path or sample/candidate ID.")
        if args.action == "resample":
            if args.root_frequency_hz is None:
                raise BalagError("Own resampling requires --root-frequency-hz.")
            from .resampling import resample
            return resample(Path(args.source).resolve(), root, bars=args.bars, solo=args.solo,
                            sample_rate=args.sample_rate, root_frequency_hz=args.root_frequency_hz)
        if args.action == "import":
            fn = assets.add_candidate if args.candidate else assets.import_sample
            return fn(root, Path(args.source).resolve())
        if args.action == "promote":
            return assets.promote_candidate(root, args.source)
        if args.action == "audition":
            record = assets.load_asset(root, args.source)
            return {"asset": record, "audio": str(root / record["path"]),
                    "next": "Use analyze, view or listen on the audio path."}
        return assets.process_sample(root, Path(args.source).resolve(), json.loads(args.operations),
                                      candidate=args.candidate)
    if args.command == "ref":
        from .assets import add_reference
        if args.action == "add":
            return add_reference(root, args.source if "://" in args.source else Path(args.source).resolve())
        from .references import reference_targets
        result = reference_targets(root, args.source, tempo=args.tempo,
                                   beats_per_bar=args.beats_per_bar, tonal=not args.no_tonal)
        return save_report(result, args.output)
    if args.command in ("analyze", "view"):
        manifest = json.loads(Path(args.manifest).read_text()) if args.manifest else None
        project = load(root) if (root / "balag.toml").exists() else None
        clip = args.clip or (manifest["mix"] if manifest else None)
        if not clip:
            raise BalagError("Supply an audio path or --manifest render.json.")
        if args.command == "view":
            from .views import view
            return view(args.kind, clip, args.output, project=project, manifest=manifest,
                        against=args.against)
        from .analysis import analyze_file, analyze_render, score_targets
        result = (analyze_render(manifest, project=project) if manifest
                  else analyze_file(clip, project=project, bars=args.bars))
        if args.targets:
            from .references import load_targets
            result["targets"] = score_targets(result.get("mix", result),
                                                load_targets(args.targets))
        return result
    if args.command == "diff":
        from .comparison import compare_files, compare_revisions, compare_sources
        from .references import load_targets
        if args.source_only:
            if args.bars or args.solo or args.stems or args.image or args.targets:
                raise BalagError("--source-only compares complete source; omit audio/target options.")
            result = compare_sources(root, args.before, args.after)
        else:
            targets = load_targets(args.targets) if args.targets else None
            if args.revisions:
                result = compare_revisions(root, args.before, args.after, bars=args.bars,
                                           solo=args.solo, stems=args.stems, image=args.image,
                                           targets=targets)
            else:
                if args.bars or args.solo or args.stems:
                    raise BalagError("--bars, --solo and --stems require --revisions.")
                result = compare_files(args.before, args.after, image=args.image, targets=targets)
        return save_report(result, args.output)
    if args.command == "doctor":
        import importlib.metadata
        import shutil
        tools = {name: shutil.which(name) for name in ("scsynth", "ffmpeg", "uv")}
        packages = {}
        for name in ("supriya", "numpy", "scipy", "soundfile", "pyloudnorm", "matplotlib", "jsonschema"):
            try:
                packages[name] = importlib.metadata.version(name)
            except importlib.metadata.PackageNotFoundError:
                packages[name] = None
        return {"version": __version__, "tools": tools, "packages": packages,
                "ready": all(tools.values()) and all(packages.values()),
                "render_ready": bool(tools["scsynth"] and tools["ffmpeg"]
                                     and all(packages.values()))}
    if args.command == "schema":
        from .project import OPS
        from .schemas import catalog, document
        if args.topic == 'spatial-adm-master':
            from .spatial_adm_export import schema
            return schema()
        if args.topic == 'spatial-surround':
            from .spatial_surround import schema
            return schema()
        if args.topic == 'spatial-speaker-delivery':
            from .spatial_speaker_delivery import schema
            return schema()
        if args.topic == 'spatial-field-chunk':
            from .spatial_field_stream import chunk_schema
            return chunk_schema()
        if args.topic == 'spatial-field-sequence':
            from .spatial_field_sequence import schema
            return schema()
        if args.topic == 'spatial-field-stream':
            from .spatial_field_stream import schema
            return schema()
        if args.topic == 'spatial-field':
            from .spatial_field import schema
            return schema()
        if args.topic == 'spatial-scene':
            from .spatial_scene import schema
            from .spatial_objects import schema as objects_schema
            from .spatial_trajectory import schema as trajectory_schema
            from .spatial_room_scene import schema as room_schema
            from .spatial_production_scene import schema as production_schema
            from .spatial_projection_scene import schema as projection_schema
            return {'$schema': 'https://json-schema.org/draft/2020-12/schema',
                    'oneOf': [schema(), objects_schema(), trajectory_schema(), room_schema(), production_schema(), projection_schema()]}
        if args.topic == 'spatial-targets':
            from .spatial_reports import schema
            return {'$schema': 'https://json-schema.org/draft/2020-12/schema', 'oneOf': [schema(), schema(2)]}
        if args.topic in ('circuit-component-variation','circuit-instrument-v20'):
            return document(args.topic)
        if args.topic == 'circuit-native':
            from .circuit_native import schema
            return schema()
        if args.topic == 'circuit-native-v2':
            from .circuit_native2 import schema
            return schema()
        if args.topic in ('circuit-oscillator', 'circuit-vca', 'circuit-envelope', 'circuit-instrument-v19'):
            from .circuit19 import oscillator_schema, vca_schema, envelope_schema, document as voice_document
            return {'circuit-oscillator': oscillator_schema, 'circuit-vca': vca_schema,
                'circuit-envelope': envelope_schema, 'circuit-instrument-v19': lambda: voice_document('instrument-v19')}[args.topic]()
        if args.topic in ('circuit-ladder', 'circuit-instrument-v18'):
            from .circuit18 import processor_schema, document as circuit_document
            return processor_schema() if args.topic == 'circuit-ladder' else circuit_document('instrument-v18')
        if args.topic in ('circuit', 'circuit-instrument'):
            from .circuit17 import processor_schema, document as circuit_document
            return processor_schema() if args.topic == 'circuit' else circuit_document('instrument-v17')
        if args.topic == "voiceleading":
            from .voiceleading import schema
            return schema()
        if args.topic == "feedback":
            from .feedback import schema
            return schema()
        if args.topic == "ensemble":
            from .ensemble import schema
            return schema()
        if args.topic in ('sample-map', 'sample-selection'):
            from .sample_map import schema, selection_schema
            return schema() if args.topic == 'sample-map' else selection_schema()
        if args.topic == 'sample-capture':
            from .sampler_capture import schema
            return schema()
        if args.topic == "production-revision":
            from .production import schema
            return schema()
        if args.topic == "production-session":
            from .production_session import schema
            return schema()
        if args.topic == "production-fields":
            from .production_fields import schema
            return schema()
        if args.topic == 'production-surround':
            from .production_surround import schema
            return schema()
        if args.topic == 'production-surround-remote':
            from .production_surround_remote import schema
            return schema()
        if args.topic == "production-field-remote":
            from .production_field_remote import schema
            return schema()
        if args.topic == 'instrument-workbench':
            from .workbench import schema
            return schema()
        if args.topic == "production-cache-plan":
            from .production_cache import schema
            return schema()
        if args.topic == "production-room-cache-plan":
            from .production_room_cache import schema
            return schema()
        if args.topic == "audition-package":
            from .audition_package import schema
            return schema()
        if args.topic == "remote-audition":
            from .production_remote import schema
            return schema()
        if args.topic == "expression-plan":
            from .arrangement_expression import schema
            return schema()
        if args.topic in ("motif", "music", "music-operations"):
            from .music_schema import motif_schema, music_schema, operation_schema
            return {"motif": motif_schema, "music": music_schema,
                    "music-operations": lambda: {"type": "array", "maxItems": 64,
                                                  "items": operation_schema()}}[args.topic]()
        if args.topic == "context":
            from .context import annotation_schema
            return annotation_schema()
        if args.topic:
            return document(args.topic)
        return {"schema_version": 1, "notation": {"hit": "x", "rest": "~", "note": "C#3",
                "subdivision": "[x ~ x]", "repeat": "x*4", "cycle": "one bar"},
                "files": ["balag.toml", "patterns.toml", "arrangement.toml", "instruments/*.toml"],
                "graph_operations": {k: sorted(v) for k, v in OPS.items()},
                "schemas": catalog(), "context_annotations_schema": "balag schema context --json",
                "source_docs": "docs/SOURCE.md", "commands": parser().format_help(),
                "spatial_scene_schema": "balag schema spatial-scene --json",
                "spatial_targets_schema": "balag schema spatial-targets --json",
                "spatial_field_schema": "balag schema spatial-field --json",
                "spatial_field_stream_schema": "balag schema spatial-field-stream --json",
                "spatial_field_chunk_schema": "balag schema spatial-field-chunk --json",
                "spatial_field_sequence_schema": "balag schema spatial-field-sequence --json",
                "spatial_speaker_delivery_schema": "balag schema spatial-speaker-delivery --json",
                "spatial_ADM_master_schema": "balag schema spatial-adm-master --json"}
    if args.command == "docs":
        return {"version": __version__,
                "quickstart": ["balag doctor --json", "balag init song --json",
                "balag --project song lint --json",
                "balag --project song context --bars 1-4 --json",
                "balag --project song render --bars 1-4 --output first.wav --json > first.json",
                "balag --project song analyze --manifest first.json --json"],
                "docs_location": "Paths are relative to the matching source checkout.",
                "docs": {"start": "docs/GETTING_STARTED.md", "integrations": "docs/AGENT_INSTALL.md",
                         "design": "docs/DESIGN.md", "source": "docs/SOURCE.md",
                         "controls": "docs/CONTROLS.md",
                         "modulation": "docs/MODULATION.md",
                         "inserts": "docs/INSERTS.md",
                         "buses": "docs/BUSES.md",
                         "routing_automation": "docs/ROUTING_AUTOMATION.md",
                         "production_controls": "docs/PRODUCTION_CONTROLS.md",
                         "voice_controls": "docs/VOICE_CONTROLS.md",
                         "expressive_controls": "docs/EXPRESSIVE_CONTROLS.md",
                         "operator_synthesis": "docs/OPERATOR_SYNTHESIS.md",
                         "resonant_synthesis": "docs/RESONANT_SYNTHESIS.md",
                         "waveform_synthesis": "docs/WAVEFORM_SYNTHESIS.md",
                         "granular_synthesis": "docs/GRANULAR_SYNTHESIS.md",
                         "dynamics_depth": "docs/DYNAMICS_DEPTH.md",
                         "patch_catalog": "docs/PATCH_CATALOG.md",
                         "agent_roles": "docs/AGENT_ROLES.md",
                         "effect_automation": "docs/EFFECT_AUTOMATION.md",
                         "analysis": "docs/ANALYSIS.md",
                         "preparation": "docs/PREPARATION.md",
                         "score_study": "docs/SCORE_STUDY.md",
                         "context": "docs/CONTEXT_FORMAT.md",
                         "authoring": "docs/AUTHORING.md",
                         "musical_authoring": "docs/MUSICAL_AUTHORING.md",
                         "performance": "docs/PERFORMANCE.md",
                         "feedback": "docs/FEEDBACK.md",
                         "production_workflow": "docs/PRODUCTION_WORKFLOW.md",
                         "render_compiler": "docs/RENDER_COMPILER.md",
                         "production_recovery": "docs/PRODUCTION_RECOVERY.md",
                         "production_sessions": "docs/PRODUCTION_SESSIONS.md",
                         "instrument_workbench": "docs/INSTRUMENT_WORKBENCH.md",
                         "connected_voices": "docs/SOURCE21.md",
                         "ensemble": "docs/ENSEMBLE_DIAGNOSTICS.md",
                         "multisample_instruments": "docs/MULTISAMPLE_INSTRUMENTS.md",
                         "circuit_source": "docs/CIRCUIT_SOURCE17.md",
                         "context_diff": "docs/CONTEXT_DIFF.md",
                         "audition_jobs": "docs/AUDITION_JOBS.md",
                         "listener": "docs/LISTENERS.md", "status": "docs/STATUS.md"},
                "policy": "Run local audio serially with at least 1500 MiB available RAM. "
                          "Remote production follows the captured handle's explicit worker limit."}
    if args.command == "init":
        import importlib.resources
        import shutil
        from shlex import join
        destination = Path(args.directory).resolve()
        if destination.exists() and any(destination.iterdir()):
            raise BalagError("Init requires an empty directory; choose a new project path.")
        template = importlib.resources.files("balag") / "template"
        shutil.copytree(str(template), destination, dirs_exist_ok=True)
        return {"project": str(destination), "bars": 32,
                "next": join(["balag", "--project", str(destination), "lint", "--json"])}
    if args.command == "context":
        from .context import query_context
        return query_context(root, bars=args.bars, tracks=args.tracks, detail=args.detail,
                             max_bytes=args.max_bytes, cursor=args.cursor, annotations=args.annotations)
    if args.command == "source":
        if args.action == "bundle":
            from .context import export_bundle
            return export_bundle(root, args.output, annotations=args.annotations)
        if args.action == "format":
            from .authoring import format_project
            return format_project(root, args.output, compact_notes=args.compact_notes)
        if args.action == "diff":
            from .context_diff import semantic_diff
            return semantic_diff(args.before, args.after, bars=args.bars,
                                 tracks=args.tracks, max_bytes=args.max_bytes)

    project = load(root)
    if args.command == "milestone":
        from . import milestone
        required = {"record": 1, "critique": 1, "compare": 2, "status": 0}[args.action]
        if len(args.labels) != required:
            raise BalagError(f"milestone {args.action} requires {required} iteration labels.")
        return getattr(milestone, args.action)(project, *args.labels, args.protocol)
    if args.command == "lint":
        return {"ok": True, "project_hash": project.identity, "events": len(project.events()),
                "tracks": ["track:" + t["id"] for t in project.tracks],
                "duration_seconds": project.duration_seconds}
    if args.command == "score":
        return project.score()
    if args.command == "render":
        from contextlib import nullcontext
        from .progress import observe
        from .render import render
        options = {}
        if args.native_bundle is not None or args.native_id is not None:
            options.update(native_bundle=args.native_bundle, native_id=args.native_id)
        if args.gain_backend == 'streaming':
            from .gain_streaming import StreamingGainProcessor
            options['gain_processor'] = StreamingGainProcessor()
        def report(event, cache_path):
            print('BALAG_PROGRESS=' + json.dumps(event, allow_nan=False), file=sys.stderr, flush=True)
        with observe(report) if args.progress else nullcontext():
            return render(project, stems=args.stems, solo=args.solo, bars=args.bars,
                          output=args.output, refresh=args.refresh, **options)
    raise BalagError("Unknown command.")


def save_report(result, output):
    if output:
        path = Path(output).resolve()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(result, indent=2, allow_nan=False) + "\n")
    return result


def main():
    limit_threads()
    args = parser().parse_args()
    try:
        result = dispatch(args)
        bounded = ((args.command == "production" and args.action in ("processed-source-plan", "processed-source-inspect", "processed-sequence-plan", "processed-sequence-inspect", "processed-session-create", "processed-session-inspect", "processed-session-work", "processed-session-adopt", "processed-remote-create", "processed-remote-inspect", "processed-remote-run", "processed-remote-recover", "processed-remote-locate"))
                   or args.command == "context"
                   or args.command == 'spatial'
                   or (args.command == 'workbench' and args.action in ('inspect','compare-plan','diff'))
                   or args.command == 'circuit'
                   or args.command == "ensemble"
                   or args.command == "sampler"
                   or (args.command == "production" and args.action in ("inspect", "package-plan", "package-inspect", "package-mp3-inspect", "status", "cache-plan", "room-cache-plan", "session-inspect", "session-compare-plan", "session-field-create", "session-field-inspect", "session-surround-create", "session-surround-inspect", "session-surround-adopt"))
                   or (args.command == "feedback" and args.action == "inspect")
                   or (args.command == "source" and args.action == "diff")
                   or (args.command == "music" and args.action in ("inspect", "voicelead")))
        if bounded:
            print(json.dumps(result, ensure_ascii=False, separators=(",", ":"), allow_nan=False))
        else:
            print(json.dumps(result, indent=2, allow_nan=False))
        return 1 if args.command == 'spatial' and args.action == 'assess' and not result['pass'] else 0
    except (BalagError, OSError, ValueError, KeyError, TypeError) as e:
        if getattr(args, "json", False):
            print(json.dumps({"ok": False, "error": str(e), "type": type(e).__name__}))
        else:
            print(f"balag: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
