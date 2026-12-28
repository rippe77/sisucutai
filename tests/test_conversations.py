from collections import defaultdict
import json
from pathlib import Path
import subprocess
import threading
import uuid

import pytest
from PIL import Image

from sisucutai import adaptive, camera, luna, luna_worker, recap, story
from sisucutai.core import Catalog, Config, ROOT, ScoutError


def test_usage_counts_each_recording_once_even_when_detail_times_sort_earlier():
    def batch(n,**fields):
        return dict(usage=dict(input_tokens=n,cached_input_tokens=n//2,output_tokens=n//10),**fields)
    stats=recap.overview(dict(ready=2,images=4,videos=[
        dict(measurements=0,batches=[batch(130,turn=2),batch(40,turn=1),batch(20)]),
        dict(measurements=0,batches=[batch(50,turn=1)])]))
    assert stats["batches"]==4
    assert stats["conversation_usage"]==dict(input_tokens=180,cached_input_tokens=90,output_tokens=18)
    assert stats["usage"]==dict(input_tokens=200,cached_input_tokens=100,output_tokens=20)


def test_resume_requires_exact_thread_and_new_attachments(monkeypatch):
    first, other = str(uuid.uuid4()), str(uuid.uuid4())
    ids = iter([first,first,other])
    calls = []

    def run(args, **kw):
        assert "--ephemeral" not in args and "--last" not in args
        assert "read-only" in args and "shell_tool" in args
        assert args[args.index("-m")+1]==luna.MODEL
        if calls:
            assert args[args.index("resume")+1] == first
            assert "multi_agent" in args
        else:
            assert "resume" not in args and "--no-subagents" in args
        files = list(Path(kw["cwd"]).glob("*.jpg"))
        assert len(files)==1
        with Image.open(files[0]) as image:
            assert not image.getexif() and "comment" not in image.info
        calls.append(kw["input"])
        events = [dict(type="thread.started", thread_id=next(ids)),
                  dict(type="item.completed",item=dict(type="agent_message",text='{"word":"ok"}')),
                  dict(type="turn.completed",usage=dict(input_tokens=42))]
        return subprocess.CompletedProcess(args,0,stdout="\n".join(map(json.dumps,events)))

    monkeypatch.setattr(luna.subprocess,"run",run)
    sample=Image.new("RGB",(32,32))
    sample.info["comment"]=b"private"
    schema=story.structure(word=story.TEXT)
    _,meta=luna.invoke("one",schema,[sample],thread="")
    luna.invoke("two",schema,[sample],thread=meta["thread_id"])
    with pytest.raises(ScoutError,match="changed"):
        luna.invoke("mismatch",schema,[sample],thread=first)
    with pytest.raises(ScoutError,match="thread ID"):
        luna.invoke("unsafe",schema,[sample],thread="--last")
    assert calls==["one","two","mismatch"]


@pytest.fixture(params=["classic", "split"])
def library(tmp_path,monkeypatch,request):
    cfg=Config(ROOT/"settings.example.toml")
    cfg.root=tmp_path/"data"
    cfg.split = request.param == "split"
    cfg.vision.update(workers=4,backend="codex",retry_limit=1,astra_context=False)
    cat=Catalog(cfg)
    assets={str(i):dict(asset_id=str(i),kind="flat",sha256=str(i),duration_ms=52000,
                        range=[0,52000],creation_time=None) for i in range(1,6)}
    cat.put("manifest","p",dict(id="M",assets=assets))
    cat.put("roots","p",["example"])
    monkeypatch.setattr(Catalog,"check_media",lambda *a:None)
    monkeypatch.setattr(luna.Luna,"check",lambda self:None)
    monkeypatch.setattr(camera,"presentation",lambda *args:[[i,i] for i in range(0,52000,40)])
    monkeypatch.setattr(recap,"signals",lambda *args:[])
    coordinator=threading.get_ident()

    def projected(c,a,times):
        assert threading.get_ident()==coordinator
        return [Image.new("RGB",(32,16),(int(a["asset_id"]),0,0)) for t in times]

    monkeypatch.setattr(recap,"projected",projected)
    try:
        yield cat,assets
    finally:
        cat.db.close()


def response(thread,ts):
    return dict(summary="Batch",recording_summary=f"Story up to {ts[-1]}",
                usage=dict(thread_id=thread,input_tokens=5,output_tokens=3,cached_input_tokens=1),
                items=[dict(view="flat",subject="cyclist",activity="cycling",mount="helmet",
                            cue="Road",visibility=.8,confidence=.8,spray=0,depth=0,value=8) for t in ts])


def test_parallel_across_recordings_serial_within_each(library,monkeypatch):
    cat,assets=library
    barrier=threading.Barrier(4,timeout=8)
    calls=defaultdict(list)
    threads={i:str(uuid.uuid4()) for i in assets}
    def infer(images,kind,times,stage,thread,client,profile):
        assert profile is None
        aid=str(images[0].getpixel((0,0))[0])
        assert all(str(im.getpixel((0,0))[0])==aid for im in images)
        assert 1<=len(images)==len(times)<=12 and times==sorted(set(times))
        assert thread==(threads[aid] if calls[aid] else "")
        if not calls[aid] and aid!="5":
            barrier.wait()
        calls[aid].append((stage,times))
        return response(threads[aid],times)
    monkeypatch.setattr(adaptive,"observe",infer)
    first=adaptive.analyze(cat,"p",limit=4)
    assert first["general_ready"]==4 and first["scheduled"]==4 and len(calls)==4
    second=adaptive.analyze(cat,"p")
    assert second["general_ready"]==5 and second["analyzed"]==1
    assert adaptive.analyze(cat,"p")["calls"]==0
    for aid,a in assets.items():
        batches=adaptive.batches(cat,a)
        assert [x[0] for x in calls[aid]]==["coarse","coarse","detail"]
        assert [b["turn"] for b in batches]==[1,2,3]
        assert cat.get("adaptive_thread",adaptive.signature(a))==threads[aid]
        video=recap.report(cat,"p")["videos"][int(aid)-1]
        assert video["recording_summary"]==batches[-1]["recording_summary"]
        assert threads[aid] not in json.dumps(video)


def test_pause_reopen_and_retry_same_session(library, monkeypatch):
    cat,assets=library
    session=str(uuid.uuid4())
    requests=[]
    def infer(images,kind,times,stage,thread,client,profile):
        requests.append((times,thread))
        if len(requests)==1:
            db=Catalog(cat.cfg)
            db.put("pause","p",True)
            db.db.close()
        if len(requests)==2:
            raise ScoutError("CODEX_RESPONSE","incomplete")
        return response(session,times)
    monkeypatch.setattr(adaptive,"observe",infer)
    pause=adaptive.analyze(cat,"p",asset="1")
    assert pause["paused"] and pause["calls"]==1 and not pause["general_ready"]
    reopened=Catalog(cat.cfg)
    try:
        result=adaptive.analyze(reopened,"p",asset="1")
        assert result["general_ready"]==1 and result["calls"]==2 and result["retries"]==1
        assert result["revision_checks"]==0
        assert requests[0][1]=="" and all(v[1]==session for v in requests[1:])
        assert requests[1]==requests[2] and set(requests[0][0]).isdisjoint(requests[1][0])
        assert adaptive.analyze(reopened,"p",asset="1")["calls"]==0
        with pytest.raises(ScoutError,match="does not belong"):
            adaptive.analyze(reopened,"p",asset="2")
        assert not adaptive.batches(reopened,assets["2"])
    finally:
        reopened.db.close()


def test_preserve_independent_results_and_ignore_them_for_new_session(library,monkeypatch):
    cat,assets=library
    key=adaptive.independent_signature(assets["1"])
    cat.put("adaptive_index",key,["old"])
    cat.put("adaptive_batch","old",dict(items=[dict(t=2000)]))
    cat.put("adaptive_complete",key,True)
    assert adaptive.items(cat,assets["1"])==[dict(t=2000)]
    session=str(uuid.uuid4())
    monkeypatch.setattr(adaptive,"observe",lambda images,kind,times,stage,thread,client,profile:response(session,times))
    result=adaptive.analyze(cat,"p",asset="1")
    assert result["calls"]==3 and result["revision_checks"]==0 and result["hits"]==0
    assert cat.get("adaptive_index",key)==["old"] and cat.get("adaptive_complete",key)
    assert cat.get("adaptive_batch","old")==dict(items=[dict(t=2000)])
    assert all("turn" in b for b in adaptive.batches(cat,assets["1"]))


def test_legacy_low_x4_tiers_resume_and_overlay(library,monkeypatch):
    cat,assets=library
    a=assets["1"]
    a["kind"]="x4"
    a["proxy"]={"sha256":"P"}
    cat.put("manifest","p",dict(id="M",assets=assets))
    session=str(uuid.uuid4())
    calls=[]
    def infer(self,prompt,shape,images,*,thread,effort):
        assert thread == (session if calls else "")
        calls.append(effort)
        n=len(images)
        rows=[dict(slot=i+1,mount="selfie",view="v4",subject="rider",box=[20,40,230,610],confidence=.91)
              for i in range(n)]
        data=dict(items=rows,summary="mount")
        if effort=="medium":
            assert images[0].size==(648,736)
            if calls.count("medium")==1:
                db=Catalog(cat.cfg)
                db.put("pause","p",True)
                db.db.close()
        else:
            data["recording_summary"]=effort
            for row in rows:
                row.update(view="v1",mount="helmet",activity="riding",setting="trail",
                           visibility=.8,spray=0,depth=0,value=8,cue="turn",tags=["bike"])
            if effort=="low":
                rows[0]["visibility"]=.15
            else:
                rows[0]["cue"]="fall"
        return data,dict(thread_id=session,input_tokens=20,output_tokens=6,cached_input_tokens=10,
                         transport="app-server",effort=effort)
    monkeypatch.setattr(luna_worker.Worker,"invoke",infer)
    monkeypatch.setattr(recap,"projected",lambda c,a,ts:[Image.new("RGB",(640,680)) for _ in ts])
    # Simulate the catalogue at the end of the earlier Low-only sampling phase.
    clock = camera.presentation(cat,a)
    thread = ""
    requested = adaptive.coarse([],0,52000,[])
    for stage in ("coarse","detail"):
        times = sorted({camera.nearest(clock,t)[0] for t in requested})
        for i in range(0,len(times),12):
            group = times[i:i+12]
            data,usage = infer(None,"",{},[None]*len(group),thread=thread,effort="low")
            data["usage"] = usage
            thread = adaptive._save_turn(cat,adaptive.signature(a),"1",stage,group,data,thread)
        requested = adaptive.detail(adaptive.items(cat,a),0,52000)
    first=adaptive.analyze(cat,"p",asset="1")
    assert first["paused"] and not first["general_ready"] and "high" in calls
    before=len(calls)
    second=adaptive.analyze(cat,"p",asset="1")
    # 13 coarse + 12 detail. Twelve camera checks are saved before the pause.
    assert second["general_ready"]==1 and calls[before:]==["medium","medium"]
    assert adaptive.analyze(cat,"p",asset="1")["calls"]==0
    original=adaptive.history(cat,a)[0]["items"][0]
    assert original["view"]=="v1" and original["cue"]=="turn"
    resolved=adaptive.items(cat,a)
    assert all(r["view"]=="v4" and r["mount"]=="selfie" for r in resolved)
    assert resolved[0]["verified_by"]=="high" and resolved[0]["cue"]=="fall"
    result=recap.overview(recap.report(cat,"p"))
    assert result["reviewed_images"]["camera"]==len(resolved)
    assert result["conversation_usage"]["input_tokens"]==20*len(calls)
    assert result["conversation_images"]==len(resolved)


def test_historical_correction_survives_new_visual_turns(library,monkeypatch):
    cat,assets=library
    a=assets["1"]
    session=str(uuid.uuid4())
    monkeypatch.setattr(adaptive,"observe",lambda images,kind,times,stage,thread,client,profile:response(session,times))
    result=adaptive.analyze(cat,"p",asset="1")
    assert result["general_ready"]==1 and result["revision_checks"]==0
    key=adaptive.signature(a)
    index=cat.get("adaptive_index",key)
    first,second=adaptive.items(cat,a)[:2]
    # A previous release stored its text-only review as a separate turn in this thread.
    change=dict(t=first["t"],evidence_ms=second["t"],reason="The next view reveals the rider standing up.",
                before=dict(cue="Road"),update=dict(cue="The rider is down",activity="fall",tags=["fall"]))
    historical=dict(stage="reconsider",turn=len(index)+1,review="previous",revision_policy="previous",
                    items=[],corrections=[change],recording_summary="Saved summary",
                    usage=dict(input_tokens=12,cached_input_tokens=2,output_tokens=4))
    cat.put("adaptive_batch","old-check",historical)
    cat.put("adaptive_index",key,[*index,"old-check"])
    assert recap.report(cat,"p")["videos"][0]["recording_summary"]=="Saved summary"
    assert adaptive.analyze(cat,"p",asset="1")["calls"]==0
    window=adaptive.analyze(cat,"p",asset="1",start=0,end=500)
    assert window["calls"]==1 and window["revision_checks"]==0 and window["general_ready"]==1
    assert adaptive.analyze(cat,"p",asset="1",start=0,end=500)["calls"]==0
    turns=adaptive.history(cat,a)
    assert turns[-1]["stage"]=="targeted" and turns[-2]==historical
    assert turns[0]["items"][0]["cue"]=="Road"
    current=next(s for s in adaptive.items(cat,a) if s["t"]==first["t"])
    assert current["cue"]=="The rider is down" and current["correction"]["evidence_ms"]==second["t"]
    report=recap.report(cat,"p")
    assert recap.overview(report)["revision_checks"]==recap.overview(report)["corrections"]==1
    assert recap.search(report,"fall")["items"]
    folder = cat.cfg.analysis_dir("p")
    assert (folder / "conversation.json").is_file()
    assert any((folder / "recap-frames").glob("*.jpg"))
    assert "Revised using" in (folder / "conversation.html").read_text(encoding="utf-8")
