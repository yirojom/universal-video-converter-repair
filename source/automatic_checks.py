"""Synthetic fixtures only. No user media or external resources required."""
import threading
import tempfile
from pathlib import Path
from unittest.mock import patch
from checks import generate,ff,digest
import repair as r
import engine as e
import salvage as s

def run(folder):
    stop=threading.Event()
    tests=[]
    def case(name,raw):
        target=folder/name
        target.write_bytes(raw)
        tests.append(target)
        return target
    def orphan(name,p):
        data=p.read_bytes()
        return case(name,data[:data.rindex(b'moov')-4])
    def wrap(name,payload):
        b=b'\0\0\0\x14ftypisom\0\0\0\1isom'+s.be(len(payload)+8)+b'mdat'+payload
        return case(name,b)
    def job(p,reference=None):
        out=r.process(p,r.AUTO,folder,reference,stop)
        print(p.name,out.status,flush=True)
        if out.path and out.path.suffix=='.mp4':
            test=r.analyze(out.path,stop)
            print('frames',test.frames,'codec',test.media.video,'audio',test.media.audio,flush=True)
            assert test.usable
            ff('-i',out.path,'-f','null','-')
        return out

    a=generate(folder/'source.mp4',extra=['-x264-params','repeat-headers=1'])
    h=generate(folder/'source.mov',v='libx265',a=None,extra=['-x265-params','repeat-headers=1:pools=2'])
    b=generate(folder/'normal.mp4')
    other=generate(folder/'other.mp4',size='320x240')
    data=b.read_bytes()
    dat=data.rindex(b'mdat')
    moov=data.rindex(b'moov')
    bad=orphan('Нет индекса 100% & [1].mp4',a)
    hevc=orphan('Потерянный индекс.mov',h)
    blocked=orphan('Только блоки.mp4',b)
    wrong_size=case('size.mp4',data[:dat-4]+b'\0'*4+data[dat:])
    lost=case('table.mp4',data[:moov-4]+b'\xff'*4+b'xxxx'+data[moov+4:])
    damaged=case('tail.mp4',data[:moov-4]+data[moov+4:])
    junk=wrap('junk.mp4',b'\0'*10240)
    ff('-f','lavfi','-i','sine=duration=2','-c:a','aac','-f','adts',folder/'tone.aac')
    tone=wrap('audio.mp4',(folder/'tone.aac').read_bytes())
    ff('-f','lavfi','-i','testsrc2=s=320x240:d=2:r=25','-c:v','mjpeg','-f','mjpeg',folder/'frames.mjpg')
    mjpeg=wrap('frames.mov',(folder/'frames.mjpg').read_bytes())
    ff('-f','lavfi','-i','testsrc2=s=320x240:d=2:r=25','-c:v','libx264','-f','h264',folder/'raw.h264')
    annex=wrap('annex.mp4',(folder/'raw.h264').read_bytes())
    combined=wrap('both.mov',(folder/'raw.h264').read_bytes()+(folder/'tone.aac').read_bytes())
    ff('-f','lavfi','-i','color=black:s=320x240:d=3:r=25','-c:v','libx264','-f','h264',folder/'dark.h264')
    black=wrap('dark.mp4',(folder/'dark.h264').read_bytes())
    ff('-f','lavfi','-i','testsrc2=s=320x240:d=0.2:r=25','-vf','tpad=stop_mode=clone:stop_duration=3',
       '-c:v','libx264',folder/'freeze.mp4')
    cases=[(bad,50),(hevc,50),(wrong_size,50),(lost,50),(damaged,50),(annex,50),(combined,50),(mjpeg,50)]
    original={p:digest(p) for p in folder.iterdir()}
    failed=[]
    with patch('repair.recover_atoms',side_effect=AssertionError('Premature use of reference')):
        for p,count in cases:
            result=job(p,other)
            if (not result.path or result.path.suffix!='.mp4' or r.analyze(result.path,stop).frames!=count or
                result.status not in (r.OK,r.PART) or (p==combined and not r.analyze(result.path,stop).audible)):
                failed.append(p.name)
                print(result.report)
        sound=job(tone)
        assert sound.status==r.PART and sound.path.suffix=='.m4a',sound.report
        assert job(junk).status==r.FAIL
        assert job(black).status==r.FAIL
        empty=case('empty.mp4',b'')
        assert job(empty).status==r.FAIL
    assert r.analyze(folder/'freeze.mp4',stop).freezes>0
    assert job(blocked).status==r.REF
    for p in (h,other):
        result=job(blocked,p)
        if result.path or 'Эталон отклонён' not in result.report:
            print(result.report)
            failed.append('reference '+p.name)
    assert job(blocked,b).path is not None
    existing=folder/(bad.stem+'_repaired.mp4')
    if existing.exists():
        sha=digest(existing)
        result=job(bad)
        assert result.path!=existing and digest(existing)==sha
    event=threading.Event()
    def abort(label,fraction):
        if fraction>=.55:
            event.set()
    try:
        r.process(bad,r.AUTO,folder,None,event,abort)
        failed.append('cancel')
    except e.Cancelled:
        pass
    assert all(digest(p)==sha for p,sha in original.items())
    assert not list(folder.glob('.uvcr-work-*'))
    assert not failed,failed
    print('PASS automatic',len(original),'unchanged files')

if __name__=='__main__':
    with tempfile.TemporaryDirectory(prefix='uvcr-auto-') as name:
        run(Path(name))
