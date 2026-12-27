"""Offline checks for process reuse, privacy, validation and review routing."""
import base64
from io import BytesIO
import uuid

import pytest
from PIL import Image

from sisucutai import luna, luna_worker, tiered, story
from sisucutai.core import ScoutError


def test_separated_camera_panels_and_metadata():
    source = Image.new("RGB",(640,680),"white")
    for n in range(4):
        source.paste((50*n,20,80), ((n%2)*320, (n//2)*180, (n%2+1)*320, (n//2+1)*180))
    labelled = tiered.sheet(source)
    for n in range(4):
        assert labelled.getpixel(((n%2)*328+160,(n//2)*208+118)) == (50*n,20,80)
    assert labelled.getpixel((320,510))==(255,255,255)
    labelled.info["comment"]=b"private"
    data = luna_worker.attachment(labelled)
    with Image.open(BytesIO(base64.b64decode(data["url"].split(",")[1]))) as image:
        assert max(image.size)<=768 and not image.getexif() and "comment" not in image.info
    with pytest.raises(ScoutError):
        luna_worker.attachment(Image.new("RGB",(768,769)))


def test_difficult_context_and_exclusions():
    rows = [dict(t=t,activity="walking",cue="walking",tags=[],visibility=1,confidence=1,spray=0)
            for t in (0,10000,11000,12000,13000,14000,24000)]
    assert not list(tiered.groups(rows,[],"flat"))
    rows[2]["tags"]=["loss_of_balance"]
    assert tiered.difficult(rows)==[10000,11000,12000,13000,14000]
    rows[2]["tags"]=[]
    rows[2]["visibility"]=.15
    groups = list(tiered.groups(rows,[dict(stage="verify",key="first",items=[rows[2]])],"x4"))
    assert groups[0]==("verify",[10000,12000,13000,14000])
    assert groups[1]==("camera",[r["t"] for r in rows])


def test_split_transition_takes_one_ordered_review_with_context():
    rows=[dict(t=i*250,visibility=.6) for i in range(28)]
    rows[12]["visibility"]=.03
    reviews=[dict(key="a",stage="verify",items=rows[:12]),dict(key="b",stage="verify",items=rows[12:24])]
    groups=list(tiered.transitions(rows,reviews))
    assert len(groups)==1 and len(groups[0])==12 and groups[0]==sorted(set(groups[0]))
    assert {0,2750,3000,6750}.issubset(groups[0])
    assert not list(tiered.transitions(rows,[dict(key="one",stage="verify",items=rows)]))
    reviews.append(dict(key="ab",stage="transition",items=[dict(t=t) for t in groups[0]]))
    assert not list(tiered.transitions(rows,reviews))


def test_live_session_binding(monkeypatch):
    client=luna_worker.Worker()
    ids=[str(uuid.uuid4()) for _ in range(3)]
    requests=[]
    class MockHome:
        name="empty"
    def start():
        client.home=MockHome()
        client.proc=object()
    def request(method,**params):
        requests.append((method,params))
        if method=="thread/unsubscribe":
            return {}
        assert params["sandbox"]=="read-only" and params["approvalPolicy"]=="never"
        assert params["config"]["web_search"]=="disabled"
        return dict(model=luna.MODEL,thread=dict(id=ids[1] if method=="thread/resume" else ids[0]))
    monkeypatch.setattr(client,"_open",start)
    monkeypatch.setattr(client,"_request",request)
    client._bind("")
    client._bind(ids[0])
    client._bind(ids[1])
    assert [r[0] for r in requests]==["thread/start","thread/unsubscribe","thread/resume"]
    assert requests[0][1]["ephemeral"] is False
    assert requests[1][1]["threadId"]==ids[0]
    assert requests[2][1]["threadId"]==ids[1]
    with pytest.raises(ScoutError,match="changed"):
        client._bind(ids[2])


def test_event_filter_uses_last_tokens(monkeypatch):
    client=luna_worker.Worker()
    client.thread=str(uuid.uuid4())
    def start(method,**params):
        assert method=="turn/start" and params["effort"]=="high"
        assert params["threadId"]==client.thread
        return dict(turn=dict(id="current"))
    monkeypatch.setattr(client,"_request",start)
    def event(method,**kw):
        return dict(method=method,params=dict(threadId=client.thread,turnId="current",**kw))
    events=iter([
        dict(method="item/completed",params=dict(threadId="other",item=dict(type="tool"))),
        dict(method="item/completed",params=dict(threadId=client.thread,turnId="old",item=dict(type="tool"))),
        event("item/completed",item=dict(type="agentMessage",text='{"word":"ready"}')),
        event("thread/tokenUsage/updated",tokenUsage=dict(total=dict(inputTokens=980),
              last=dict(inputTokens=70,cachedInputTokens=10,outputTokens=12))),
        event("turn/completed",turn=dict(id="current",status="completed"))])
    monkeypatch.setattr(client,"_read",lambda:next(events))
    data,meta=client._turn("sample",story.structure(word=story.TEXT),[Image.new("RGB",(32,32))],"high")
    assert data["word"]=="ready" and meta["input_tokens"]==70 and meta["effort"]=="high"
