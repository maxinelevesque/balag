"""Guarded causal headphone receiver over complete immutable master chunks."""
from collections import OrderedDict
from importlib.metadata import version
from pathlib import Path
import tempfile
import uuid

from . import spatial_master_receiver as receiver, spatial_master_stage as master
from .bounded_io import read_regular
from .errors import BalagError


def _filters(root, value):
    from .spatial_binaural import _guard
    _guard()
    import numpy as np
    from .spatial_sofa import SofaFilters
    from .spatial_field_stream_media import kernel_header
    from .spatial_field_export import write_json
    controls, directions, _ = receiver.geometry(value)
    rows = []
    with SofaFilters(root/"receiver/spatial-input"/value["filter_dataset"]["file"],48000) as source, (root/"kernels.f32").open("xb") as bank:
        if source.frames != receiver.TAPS:
            raise BalagError("Master receiver requires the qualified558-tap filters.")
        bank.write(kernel_header(len(directions)))
        for direction in directions:
            row = source.filter(direction)
            if row["frames"] != receiver.TAPS or row["delays_seconds"] != [0,0]:
                raise BalagError("Master receiver requires equal-length zero-added-delay measured filters.")
            bank.write(np.asarray(row["coefficients"],dtype="<f4").tobytes())
            rows.append({k:v for k,v in row.items() if k != "coefficients"})
        runtime = source.metadata
    value = {"contract":"spatial-master-receiver-kernel-bank-v1","plan_id":value["id"],
             "runtime":runtime,"kernels":rows,"controls":controls}
    write_json(root/"filters.json",value,maximum=receiver.MAX_METADATA)
    return value


def _samples(root, value, first, last):
    """Read requested causal support from the actual saved master prefix/PCM."""
    import numpy as np
    a,b = value["output_original_frames"]
    if not max(0,a-557) <= first < last <= b:
        raise BalagError("Master receiver requested speaker history outside its actual saved support.")
    raw = b""
    if first < a:
        prefix = master._history(root/"master/prefix.f32",min(557,a))
        raw = prefix[(first-max(0,a-557))*24:]
    if last > a:
        with (root/"master/speakers.wav").open("rb") as stream:
            stream.seek(len(master.speaker_header(b-a))+(max(first,a)-a)*24)
            raw += stream.read((last-max(first,a))*24)
    if len(raw) != (last-first)*24:
        raise BalagError("Master receiver saved speaker support is truncated.")
    return np.frombuffer(raw,dtype="<f4").reshape(-1,6).astype(np.float64)


def _ears(root, value, filters):
    from .spatial_binaural import _guard
    _guard()
    import numpy as np
    from scipy.signal import oaconvolve
    from .spatial_field_render import _writer, _write
    controls = {r["frame"]:r["kernel_indices"] for r in filters["controls"]}
    a,b = value["output_original_frames"]
    gain = 10**(value["profile"]["gain_db"]/20)
    cache = OrderedDict()
    with (root/"kernels.f32").open("rb") as bank, _writer(root/"binaural.wav",b-a,2,3) as target:
        def kernel(index):
            if index not in cache:
                bank.seek(64+index*2*receiver.TAPS*4)
                raw = bank.read(2*receiver.TAPS*4)
                if len(raw) != 2*receiver.TAPS*4:
                    raise BalagError("Truncated master receiver kernel bank.")
                cache[index] = np.frombuffer(raw,dtype="<f4").astype(np.float64).reshape(2,receiver.TAPS)
                if len(cache)>64:
                    cache.popitem(last=False)
            cache.move_to_end(index)
            return cache[index]
        for interval in receiver.intervals(value):
            start, next_frame = interval["control_frames"]
            low, high = interval["output_frames"]
            history = max(0,low-receiver.TAPS+1)
            raw = _samples(root,value,history,high)
            result = np.zeros((high-low,2),dtype=np.float64)
            alpha = np.arange(low-start,high-start,dtype=np.float64)/(next_frame-start)
            for column,speaker in enumerate(receiver.layout()):
                left_index,right_index = (controls[f][column] for f in (start,next_frame))
                left,right = kernel(left_index),kernel(right_index)
                for ear in (0,1):
                    x = oaconvolve(raw[:,speaker["channel"]],left[ear],mode="full")[low-history:high-history]
                    if left_index != right_index:
                        y = oaconvolve(raw[:,speaker["channel"]],right[ear],mode="full")[low-history:high-history]
                        x = x+alpha*(y-x)
                    result[:,ear] += x
            _write(target,result*gain)
        if b < value["source_frames"]:
            return {"kind":"explicit-nonfinal-crop-with-actual-mastered-history","sample_peak":None}
        raw = _samples(root,value,max(0,b-receiver.TAPS+1),b)
        tail = np.zeros((receiver.TAPS-1,2),dtype=np.float64)
        for speaker,index in zip(receiver.layout(),controls[b-1]):
            for ear in (0,1):
                tail[:,ear] += oaconvolve(raw[:,speaker["channel"]],kernel(index)[ear],mode="full")[len(raw):len(raw)+receiver.TAPS-1]
        peak = float(np.max(np.abs(tail*gain),initial=0))
        if peak>1e-7:
            raise BalagError("Master receiver final discarded FIR tail exceeds1e-7; extend the canonical ending.")
        return {"kind":"held-final-filter-discarded-tail","sample_peak":peak}


def render(directory, snapshot, output, *, profile=None):
    from .spatial_binaural import _guard
    _guard()  # Even cached no-ops require the authorized worker context.
    from .authoring import _directory
    from .spatial_processed_field import receiver_inputs
    from .spatial_field_export import write_json
    from .spatial_field_stream_media import kernel_info
    from .job_transport import _publish_new
    from .runtime import audio_job
    root, snapshot = _directory(directory),_directory(snapshot)
    value = receiver.plan(root,snapshot,profile)
    output = Path(output).absolute()
    _directory(output.parent)
    if output.is_relative_to(root) or output.is_relative_to(snapshot):
        raise BalagError("Master receiver output must be outside its immutable inputs.")
    if output.exists() or output.is_symlink():
        old,stored = receiver.read_export(output)
        if (stored["master_export_id"] != value["master_export_id"] or stored["profile"] != value["profile"]
                or stored["receiver_files"] != value["receiver_files"]):
            raise BalagError("Existing master receiver export binds another input or head profile.")
        return {"execution":"not_started_complete_export","preserved_implementation":old["implementation"]["id"],
                "export":receiver.inspect_export(output,max_bytes=131072)}
    staging = Path(tempfile.mkdtemp(prefix=".master-receiver-",dir=output.parent))
    try:
        with audio_job():
            (staging/"master").mkdir()
            for name in master.FILES|{"receipt.json"}:
                # Fixed closed inventory; never recursively copy a changed input.
                (staging/"master"/name).write_bytes(read_regular(root/name,master.MAX_BYTES))
            (staging/"receiver/spatial-input").mkdir(parents=True)
            for name in value["receiver_files"]:
                (staging/"receiver"/name).write_bytes(read_regular(snapshot/name,2*1024**2))
            # Freeze and recheck complete inputs before loading native filters.
            if receiver.plan(staging/"master",staging/"receiver",value["profile"]) != value:
                raise BalagError("Master receiver input changed while freezing.")
            write_json(staging/"plan.json",value)
            filters = _filters(staging,value)
            tail = _ears(staging,value,filters)
            a,b = value["output_original_frames"]
            record = master.seal({"contract":receiver.CONTRACT,"plan_id":value["id"],
                "implementation":value["implementation"],"master_export_id":value["master_export_id"],
                "files":receiver.file_facts(staging),"filter_runtime":filters["runtime"],
                "kernel_bank":kernel_info(staging/"kernels.f32",filters["kernels"],value["work"],
                    dataset_sha256=value["filter_dataset"]["sha256"]),
                "ear_geometry":receiver.ear_info(staging/"binaural.wav",b-a),"tail":tail,
                "runtime":{"libraries":{n:version(n) for n in ("numpy","scipy")}},"scope":value["scope"]})
            write_json(staging/"receipt.json",record)
            receiver.read_export(staging)
            if master.read_export(root) != master.read_export(staging/"master") or receiver_inputs(snapshot) != value["receiver_files"]:
                raise BalagError("Master receiver original input changed during processing.")
        _publish_new(staging,output)
    except BaseException:
        if staging.exists():
            staging.rename(output.with_name(output.name+"-incomplete-"+uuid.uuid4().hex[:12]))
        raise
    return {"execution":"complete","export":receiver.inspect_export(output,max_bytes=131072)}
