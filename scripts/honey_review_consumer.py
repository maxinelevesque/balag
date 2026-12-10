"""Audition-only continuous consumer of the frozen Honey session; remote DSP only."""
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import zipfile

INTENT = "4ca4fccaa84776adb369367b1707324f8f6e300a759627904dbe2f7197e8bd01"
ALLOWED_INTENTS = (INTENT, "6207a3d42086fa53b23f151d48abf93a5773575060f4280e81c9faac341369cb", "31f4f3fb3d68441e775fce9c2ca9587e3013591aef221023a92c3c9ae65c4350")
POLICY = {"target_lufs": -23.0, "decoded_peak_ceiling_dbtp": -1.2,
          "matching_lu": 0.3, "channels": "FL FR FC LFE SL SR",
          "codec": "eac3 640k dialnorm=-31; libmp3lame 320k",
          "gain": "one scalar per rendition; common loudness target backed off for every decoded peak; no limiting",
          "clock": [5008696, 7012174], "sample_rate": 48000}


FULL_INTENT = "31f4f3fb3d68441e775fce9c2ca9587e3013591aef221023a92c3c9ae65c4350"

def delivery_policy(intent):
    assert intent["id"] in ALLOWED_INTENTS
    expected = [0, 13022609] if intent["id"] == FULL_INTENT else POLICY["clock"]
    assert intent["audition_original_frames"] == expected
    return {**POLICY, "clock": expected}, (("surround",) if intent["id"] == FULL_INTENT else ("surround", "binaural", "stereo"))


def run(args):
    return subprocess.run(["ffmpeg", "-hide_banner", "-nostdin", "-threads", "1", "-filter_threads", "1", *map(str,args)],
                          check=True, capture_output=True, text=True).stderr


def meter(path, raw_channels=None):
    args = ["-f", "f32le", "-ar", "48000", "-ac", str(raw_channels), "-channel_layout",
            "5.1(side)" if raw_channels == 6 else "stereo"] if raw_channels else []
    log = run([*args, "-i", path, "-af", "loudnorm=I=-23:TP=-1.2:LRA=20:print_format=json", "-f", "null", "-"])
    value = json.loads(re.findall(r'\{[^{}]+\}', log)[-1])
    return {"lufs": float(value["input_i"]), "dbtp": float(value["input_tp"])}


def encode(root, archive):
    assert os.environ.get("BALAG_AUDIO_WORKER") == "1", "Remote worker required"
    import numpy as np
    import soundfile as sf
    from balag import spatial_processed_session as session, jobs
    from balag.job_worker import _receipt_files
    root, archive = Path(root), Path(archive)
    config=json.loads((root/"session.json").read_text())
    intent=json.loads((root/"intent/intent.json").read_text())
    policy, names = delivery_policy(intent)
    verified=session.inspect(root,expected_id=config["id"],verify=True)
    assert verified["complete"]
    report={"policy":policy,"source_commit":os.environ["BALAG_SOURCE_COMMIT"],"session_id":config["id"],
            "intent_id":intent["id"],"verified_status":verified,"chunks":[],"renditions":{}}
    with tempfile.TemporaryDirectory(dir=archive.parent) as folder:
        temp=Path(folder)
        raws={name:temp/(name+".f32") for name in names}
        handles={name:path.open("xb") for name,path in raws.items()}
        cursor=0
        peaks=np.zeros(6)
        energy=np.zeros(6)
        try:
            for row in intent["chunks"]:
                index=row["index"]
                master=json.loads((root/f"chunks/{index}/master/plan.json").read_text())
                a,b=master["output_original_frames"]
                assert a==cursor
                cursor=b
                lo,hi=max(a,policy["clock"][0]),min(b,policy["clock"][1])
                if lo>=hi:
                    continue
                source=root/"sources"/row["source_job_id"]
                req=jobs._request(source)
                mix=_receipt_files(source,req,"render")["mix.wav"]
                source_plan=next(v for v in intent["source_windows"] if v["job_id"]==row["source_job_id"])
                offset=source_plan["clock"]["original_frame_at_file_zero"]
                paths={"surround":(root/f"chunks/{index}/master/speakers.wav",lo-a),
                       "binaural":(root/f"chunks/{index}/receiver/binaural.wav",lo-a),"stereo":(mix,lo-offset)}
                report["chunks"].append({"index":index,"frames":[lo,hi],"source_job_id":row["source_job_id"]})
                for name,(path,start) in paths.items():
                    if name not in handles:
                        continue
                    with sf.SoundFile(path) as audio:
                        assert audio.samplerate==48000 and audio.channels==(6 if name=="surround" else 2)
                        audio.seek(start)
                        left=hi-lo
                        while left:
                            data=audio.read(min(left,8192),dtype="float32",always_2d=True)
                            assert len(data)>0 and np.isfinite(data).all()
                            if name=="surround":
                                peaks=np.maximum(peaks,np.max(np.abs(data),axis=0))
                                energy+=np.sum(data.astype("float64")**2,axis=0)
                            handles[name].write(data.astype("<f4").tobytes())
                            left-=len(data)
        finally:
            for handle in handles.values():
                handle.close()
        assert cursor==policy["clock"][1] and peaks[3]==0 and all(energy[i]>0 for i in (0,1,2,4,5))
        frames=policy["clock"][1]-policy["clock"][0]
        for name,path in raws.items():
            assert path.stat().st_size==frames*(24 if name=="surround" else 8)
        report.update(frames=frames,duration_seconds=frames/48000,channel_peaks=peaks.tolist(),channel_energy=energy.tolist())
        measured={n:meter(p,6 if n=="surround" else 2) for n,p in raws.items()}
        target=min(policy["target_lufs"],*(v["lufs"]+policy["decoded_peak_ceiling_dbtp"]-v["dbtp"]-1 for v in measured.values()))
        # Calibrate codecs using full continuous candidates; each retry regenerates
        # from the same saved PCM, never from a lossy intermediate.
        for attempt in range(4):
            decoded={}
            for name,path in raws.items():
                channels=6 if name=="surround" else 2
                revision = "rear-pad-plus2-" if intent["id"] != INTENT else ""
                out=temp/("Honey-in-the-Wiring-full-surround.mp4" if intent["id"] == FULL_INTENT else "Honey-in-the-Wiring-"+revision+"bars41-56-"+name+(".mp4" if channels==6 else ".mp3"))
                gain=target-measured[name]["lufs"]
                args=["-y","-f","f32le","-ar","48000","-ac",channels,"-channel_layout",
                      "5.1(side)" if channels==6 else "stereo","-i",path]
                if channels==6:
                    args += ["-f","lavfi","-i","color=c=0x182a38:s=320x180:r=10","-map","1:v:0","-map","0:a:0",
                        "-t",format(frames/48000,".12f"),"-c:v","libx264","-preset","ultrafast","-threads:v","1",
                        "-pix_fmt","yuv420p","-af",f"volume={gain}dB","-c:a","eac3","-b:a","640k",
                        "-dialnorm","-31","-map_metadata","-1","-movflags","+faststart"]
                else:
                    args += ["-af",f"volume={gain}dB","-c:a","libmp3lame","-b:a","320k"]
                run([*args,out])
                decoded[name]=meter(out)
                probe=subprocess.check_output(["ffprobe","-v","error","-show_streams","-of","json",str(out)],text=True)
                report["renditions"][name]={"file":out.name,"gain_db":gain,"input":measured[name],"decoded":decoded[name],
                    "probe":json.loads(probe),"sha256":hashlib.sha256(out.read_bytes()).hexdigest(),"bytes":out.stat().st_size}
            excess=max(v["dbtp"]-policy["decoded_peak_ceiling_dbtp"] for v in decoded.values())
            if excess<=0:
                break
            target-=excess+0.2
        assert max(v["dbtp"] for v in decoded.values()) < -1.0
        assert max(v["lufs"] for v in decoded.values())-min(v["lufs"] for v in decoded.values())<=0.3
        # Actual decoded channel checks, including intentionally silent LFE.
        decoded_channels={}
        for name,row in report["renditions"].items():
            channels=6 if name=="surround" else 2
            decoded_path=temp/(name+"-decoded.f32")
            run(["-y","-i",temp/row["file"],"-map","0:a:0","-vn","-c:a","pcm_f32le","-f","f32le",decoded_path])
            samples=np.memmap(decoded_path,dtype="<f4",mode="r").reshape(-1,channels)
            assert np.isfinite(samples).all()
            energies=np.sum(samples.astype("float64")**2,axis=0)
            assert all(energies[i]>0 for i in range(channels) if channels!=6 or i!=3)
            if channels==6:
                assert energies[3]==0
            decoded_channels[name]={"frames":len(samples),"channel_energy":energies.tolist(),
                                    "channel_peaks":np.max(np.abs(samples),axis=0).tolist()}
            del samples
        report["decoded_channels"]=decoded_channels
        report["common_target_lufs"]=target
        (temp/"technical.json").write_text(json.dumps(report,indent=2)+"\n")
        (temp/"NOTES.txt").write_text(("Honey in the Wiring, complete104bars; approved rear harmony+2dB. " if intent["id"] == FULL_INTENT else "Honey in the Wiring, bars 41–56. ")+"Approved smooth Rhodes lead, unchanged groove/composition. "
            "Rhodes/core forward; vibes right/rear and brass left/rear, whole shared returns surrounding; vibes approach front right at bridge handoff. "
            "5.1 E-AC-3 MP4 with the established small movie video track for Files/AirPods review; binaural MP3 is a fixed forward HRTF reference; stereo MP3 uses the original nonlinear stereo master. "
            "No second mastering/folding, no lossy chunk joins. Silent LFE is intentional. Device audition and musical preference remain unverified. No Atmos claim.\n")
        if intent["id"] == FULL_INTENT:
            (temp/"NOTES.txt").write_text("Honey in the Wiring, complete104bars; approved rear harmony+2dB. Continuous5.1 E-AC-3 MP4 from saved final speakers. Target-23LUFS, decoded peaks below-1dBTP. Silent LFE is intentional. No Atmos claim.\n")
        with zipfile.ZipFile(archive,"x",compression=zipfile.ZIP_STORED) as z:
            for path in sorted(temp.iterdir()):
                if path.suffix in (".mp3",".mp4",".json",".txt"):
                    z.write(path,path.name)
    assert archive.stat().st_size<=32*1024**2
    return {"bytes":archive.stat().st_size,"sha256":hashlib.sha256(archive.read_bytes()).hexdigest()}
