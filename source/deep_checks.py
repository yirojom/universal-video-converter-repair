"""Positive and negative integration tests with generated video only."""
from pathlib import Path
import tempfile,threading,hashlib
from checks import generate,ff,digest
import avc,repair as r,engine as e,salvage,deep
from mmap import mmap,ACCESS_READ

def run(root):
    st=threading.Event()
    def damaged(src,name):
        b=src.read_bytes()
        p=root/name
        p.write_bytes(b[:b.rindex(b'moov')-4])
        return p
    def job(p,mode,refs=None,extras=False):
        before=digest(p)
        out=r.process(p,mode,root,refs,st,extras=extras)
        print(p.name,mode,out.status,flush=True)
        assert before==digest(p)
        if out.path and out.path.suffix=='.mp4':
            check=r.analyze(out.path,st)
            print('Checked',check.frames,check.media.width,check.media.height,flush=True)
            assert check.usable and check.frames
            ff('-i',out.path,'-f','null','-')
        return out
    orig=generate(root/'reference.mp4',size='640x352',duration=4,extra=['-g','25','-keyint_min','25','-sc_threshold','0'])
    bad=damaged(orig,'missing.mp4')
    other=generate(root/'wrong.mp4',size='320x240')
    data=bad.read_bytes()
    ix=avc.scan(bad,salvage.inspect(bad,st),st,lambda *_:None)
    print(ix.describe())
    assert len(ix.frames)==100 and sum(x[2] for x in ix.frames)==4
    h=job(bad,r.MAXIMUM,extras=True)
    print(h.report)
    assert h.path and r.analyze(h.path,st).frames==100
    parts=root/'missing_repaired_parts'
    assert len(list(parts.glob('*.png')))==5 and (parts/'video.h264').is_file()
    candidate=job(bad,2,[other,orig])
    assert candidate.path and 'wrong.mp4' in candidate.report and 'reference.mp4' in candidate.report
    assert 'отклонён' in candidate.report.lower()
    broken=root/'gops.mp4'
    a,b,_=ix.frames[39]
    broken.write_bytes(data[:a+20]+b'\xff'*(b-a-20)+data[b:])
    recovered=job(broken,r.MAXIMUM)
    print(recovered.report)
    assert recovered.path and r.analyze(recovered.path,st).frames==89
    assert list((root/'gops_repaired_parts').glob('group-*.mp4'))
    repeat=generate(root/'inband.mp4',size='320x240',a=None,extra=['-x264-params','repeat-headers=1'])
    embedded=damaged(repeat,'inband_bad.mp4')
    raw=embedded.read_bytes()[48:]
    units=[]
    i=0
    while i+4<=len(raw):
        n=int.from_bytes(raw[i:i+4],'big')
        if not n:break
        units.append(raw[i+4:i+4+n]);i+=4+n
    for length in (4,3,2,0):
        payload=b''.join((len(v).to_bytes(length,'big') if length else avc.START)+v for v in units)
        sample=root/f'prefix-{length}.mp4'
        sample.write_bytes(embedded.read_bytes()[:40]+(len(payload)+8).to_bytes(4,'big')+b'mdat'+payload)
        info=avc.scan(sample,salvage.inspect(sample,st),st,lambda *_:None)
        print('Prefix',length,info.describe())
        assert len(info.frames)==50 and info.prefix==length
        result=job(sample,2)
        assert result.path and r.analyze(result.path,st).frames==50
    cut=root/'cutoff.mov'
    cut.write_bytes(data[:int(len(data)*.7)])
    truncated=job(cut,r.MAXIMUM)
    assert truncated.path and 25<r.analyze(truncated.path,st).frames<100
    unidentifiable=root/'false.mp4'
    unidentifiable.write_bytes(data[:48]+b'\0\0\0\x06\x67fake!\0\0\0\x04\x68abc'+b'\0'*20000)
    assert not job(unidentifiable,r.MAXIMUM).path
    event=threading.Event()
    def cancel(title,n):
        if n>=.14:event.set()
    try:
        r.process(bad,r.MAXIMUM,root,None,event,cancel)
    except e.Cancelled:pass
    else:raise AssertionError('cancel')
    assert not list(root.glob('.uvcr-*'))
    print('PASS deep',flush=True)

if __name__=='__main__':
    with tempfile.TemporaryDirectory(prefix='uvcr-deep-test-') as name:
        run(Path(name))
