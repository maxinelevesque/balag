"""Small actual-worker master controls, before the immersive musical render."""

import hashlib
import json
import math
import struct


def streamed(raw, profile, binding, widths=(8192,)):
    from balag.spatial_master import SpatialMaster, channels
    stride = len(channels(profile))*4
    processor = SpatialMaster(profile, binding)
    output, at, index = bytearray(), 0, 0
    while at < len(raw)//stride:
        end = min(at+widths[index % len(widths)], len(raw)//stride)
        output.extend(processor.process_block(raw[at*stride:end*stride], first_original_frame=at))
        at, index = end, index+1
        if len(widths) > 1:
            processor = SpatialMaster(profile, binding, state=json.loads(json.dumps(processor.checkpoint())))
    return bytes(output), processor.checkpoint()


def reference(raw, profile):
    """Independent scalar equations, no production coefficients/reduction helper."""
    frequency = 2*math.pi*profile["highpass_hz"]/48000
    c, alpha = math.cos(frequency), math.sin(frequency)/math.sqrt(2)
    b = [(1+c)/(2*(1+alpha)), -(1+c)/(1+alpha), (1+c)/(2*(1+alpha))]
    a = [-2*c/(1+alpha), (1-alpha)/(1+alpha)]
    delays = [[0.,0.] for _ in range(12)]
    envelope, output = 0., bytearray()
    for row in struct.iter_unpack("<12f", raw):
        filtered = []
        for i, sample in enumerate(row):
            if i == 3:
                filtered.append(0.)
                continue
            sample *= 10**(profile["pre_gain_db"]/20)
            value = sample*b[0]+delays[i][0]
            delays[i] = [sample*b[1]-a[0]*value+delays[i][1], sample*b[2]-a[1]*value]
            filtered.append(value)
        peak = max(abs(v) for v in filtered)
        seconds = profile["attack_seconds"] if peak > envelope else profile["release_seconds"]
        envelope = peak+math.exp(-1/(48000*seconds))*(envelope-peak)
        over = 20*math.log10(max(envelope,1e-8))-profile["threshold_dbfs"]
        slope, knee = 1/profile["ratio"]-1, profile["knee_db"]
        gain_db = slope*(over+knee/2)**2/(2*knee) if knee and -knee/2 < over < knee/2 else slope*max(over,0)
        gain = 10**((profile["saturation_output_gain_db"]+profile["post_gain_db"])/20)
        output.extend(struct.pack("<12f", *[math.tanh(v*10**((gain_db+profile["drive_db"])/20))*gain
                                            if i != 3 else 0. for i,v in enumerate(filtered)]))
    return bytes(output)


def run():
    from balag import spatial_master as master
    from balag.errors import BalagError
    from balag.spatial_binaural import _guard
    from scripts.spatial_master_probe import control
    _guard()
    legacy = master.default_profile()
    binding = {"source_id":"a"*64, "scene_id":"b"*64,
               "pose_id":"forward", "layout_id":master.layout()["id"]}
    expected = {True: "07f05578f019ae75f3c37b96767714548b34ac232301c8270cd3dffe89d6a46b",
                False: "950ba8fc5936033a7e702a1548106f105ffee8a220cc094935a5e494152fb5f4"}
    legacy_hashes = {}
    for burst in (False, True):
        raw = control(burst)
        actual, _ = streamed(raw, legacy, binding)
        got = hashlib.sha256(actual).hexdigest()
        assert got == expected[burst], "Legacy six-channel PCM differs from frozen716 control"
        legacy_hashes[str(burst)] = got
    profile = master.immersive_profile()
    binding["layout_id"] = master.layout(profile)["id"]
    controls = {}
    for burst in (False, True):
        values = bytearray()
        for frame in range(16384):
            row = [.04*math.sin(2*math.pi*(220+20*i)*frame/48000) if i != 3 else 0. for i in range(12)]
            if burst and 4096 <= frame < 8192:
                row[8] = .8*math.sin(2*math.pi*110*frame/48000)
            values.extend(struct.pack("<12f", *row))
        raw = bytes(values)
        actual, state = streamed(raw, profile, binding)
        split, resumed = streamed(raw, profile, binding, (1,17,1023,4097,8192))
        assert (actual,state) == (split,resumed)
        scalar = reference(raw, profile)
        maximum = max(abs(a[0]-b[0]) for a,b in zip(struct.iter_unpack("<f",actual),struct.iter_unpack("<f",scalar),strict=True))
        assert maximum <= 2e-7
        rows = list(struct.iter_unpack("<12f",actual))
        assert all(row[3] == 0 for row in rows)
        controls[str(burst)] = {"sha256":hashlib.sha256(actual).hexdigest(),
            "maximum_scalar_error":maximum, "front_energy":sum(r[0]**2 for r in rows[6144:8192]),
            "maximum_reduction_db":state["statistics"]["maximum_reduction_db"]}
    attenuation = 10*math.log10(controls["False"]["front_energy"]/controls["True"]["front_energy"])
    assert attenuation >= .5, "Height burst must participate in the common linked detector"
    processor = master.SpatialMaster(profile,binding)
    before = processor.checkpoint()
    for raw in (struct.pack("<12f", *([0.]*11+[float("nan")])),
                struct.pack("<12f", 0.,0.,0.,.01,*([0.]*8))):
        try:
            processor.process_block(raw,first_original_frame=0)
        except BalagError:
            pass
        else:
            raise AssertionError("Invalid immersive block admitted")
        assert processor.checkpoint() == before
    return {"pass":True, "legacy_frozen_PCM":legacy_hashes, "immersive_controls":controls,
            "height_burst_linked_front_attenuation_db":attenuation,
            "arbitrary_block_JSON_resume_exact":True, "failed_blocks_do_not_advance":True,
            "scalar_tolerance":2e-7}
