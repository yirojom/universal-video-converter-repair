"""End-to-end, generated fixtures. All state is temporary."""
from pathlib import Path
import tempfile,threading,random,subprocess,hashlib,sys,shutil
import engine as e,smart,repair as r,avc,salvage,deep
from checks import generate,ff,digest
from suite_checks import wait
from simple import Launcher,Preview
from PySide6.QtWidgets import QApplication
from PySide6.QtCore import Qt
from ui import STYLE
from unittest.mock import patch

stop=threading.Event()
def pixels(path):
    code,raw,err=e.call([e.FF,'-v','error','-xerror','-i',str(path),'-map','0:v:0','-fps_mode','passthrough',
                   '-f','framemd5','-'],stop,45)
    assert not code,err
    return [l.split(b',')[-1] for l in raw.splitlines() if not l.startswith(b'#')]

def core(root):
    store=root/'state'
    store.mkdir()
    dest=root/'results'
    dest.mkdir()
    samples=root/'examples'
    samples.mkdir()
    raw=root/'case'
    raw.mkdir()
    good=generate(samples/'good.mp4',size='320x240',duration=2,a=None,extra=['-g','12','-sc_threshold','0'])
    other=generate(samples/'wrong.mov',size='160x128',duration=1,a=None)
    data=good.read_bytes()
    cut=data[:data.rindex(b'moov')-4]
    def case(name,body):
        p=raw/name
        p.write_bytes(body)
        return p
    missing=case('Разрыв [1].avi',cut)
    base=pixels(good)
    def job(src,pool=None):
        before=digest(src)
        result=r.process(src,r.SMART,dest,pool or smart.Pool([src],near=False),stop)
        assert before==digest(src)
        print(src.name,smart.phrase(result),flush=True)
        assert result.note.exists()
        if result.path and result.path.suffix=='.mp4':
            assert r.checked_variant(result.path,stop,[]) and pixels(result.path)
        return result
    pool=smart.Pool([missing,other,good],folder=samples,root=store,near=False)
    pool.prepare(stop)
    found=job(missing,pool)
    assert found.path and pixels(found.path)==base,found.report
    assert 'wrong.mov' in found.report and 'good.mp4' in found.report
    assert 'good.mp4' not in (store/'profiles.json').read_text() and '.mov' not in (store/'profiles.json').read_text()
    lib=job(missing,smart.Pool([missing],root=store,near=False))
    assert lib.path and 'библиотека' in lib.report.lower() and pixels(lib.path)==base,lib.report
    assert lib.path!=found.path and pixels(found.path)==base
    damaged=bytearray(data)
    at=data.index(b'stsz')+12
    damaged[at:at+4]=bytes(4)
    table=case('sizes.bin',damaged)
    evidence=salvage.inspect(table,stop)
    assert evidence.tables==1 and evidence.changes[at]==data[at:at+4]
    result=job(table)
    assert result.path and pixels(result.path)==base,result.report
    ix=avc.scan(missing,salvage.inspect(missing,stop),stop,lambda *_:None)
    a,b,_=ix.frames[18]
    z=case('zero.mp4',cut[:a]+bytes(b-a)+cut[b:])
    result=job(z,smart.Pool([z],root=store,near=False))
    assert result.path and 12<=len(pixels(result.path))<50,result.report
    frag=generate(samples/'frag.mp4',size='320x240',a=None,extra=['-movflags','+frag_keyframe+empty_moov+default_base_moof','-g','12'])
    ev=salvage.inspect(frag,stop)
    assert ev.fragmented and len(ev.fragment_samples)==50
    result=job(frag)
    assert result.path and pixels(result.path)==pixels(frag)
    fragbytes=frag.read_bytes()
    broken=case('orphan.mov',fragbytes[fragbytes.index(b'moof')-4:])
    result=job(broken,smart.Pool([broken],root=store,near=False))
    assert result.path and pixels(result.path)==pixels(frag),result.report
    j=data.index(b'stts')+16
    result=job(case('time.mp4',data[:j]+bytes(4)+data[j+4:]))
    if result.path:assert len(pixels(result.path))<=len(base)
    l=generate(samples/'low.mp4',size='720x400',duration=1,a=None,extra=['-x264-params','bframes=0:8x8dct=0:ref=2','-crf','19'])
    temp=l.read_bytes()
    body=temp[temp.index(b'mdat')+4:temp.rindex(b'moov')-4]
    body=body[4+int.from_bytes(body[:4],'big'):]
    v=case('without-sei.mp4',data[:data.index(b'mdat')-4]+salvage.be(8+len(body))+b'mdat'+body)
    low=job(v)
    assert low.path and pixels(low.path)==pixels(l),low.report
    small=samples/'tiny.mp4'
    ff('-f','lavfi','-i','color=blue:size=64x64:duration=1:rate=15','-c:v','libx264','-x264-params','repeat-headers=1','-bf','0',small)
    content=small.read_bytes()
    i=content.index(b'mdat')+4
    units=[]
    while i<content.index(b'moov')-4:
        size=int.from_bytes(content[i:i+4],'big')
        if size<=255:units.append(content[i+3:i+4+size])
        i+=size+4
    single=case('single.mp4',content[:content.index(b'mdat')-4]+salvage.be(sum(map(len,units))+8)+b'mdat'+b''.join(units))
    ix=avc.scan(single,salvage.inspect(single,stop),stop,lambda *_:None)
    assert ix.prefix==1 and len(ix.frames)==15
    assert pixels(job(single).path)==pixels(small)
    for i,body in enumerate([random.Random(52).randbytes(1300000),b'\x10\x65\x88'+b'\x01\x68\x00'*30000,b'\0'*230000]):
        junk=case(f'junk{i}.mp4',data[:data.index(b'mdat')-4]+salvage.be(8+len(body))+b'mdat'+body)
        ix=avc.scan(junk,salvage.inspect(junk,stop),stop,lambda *_:None)
        assert not ix.frames and ix.prefix==-1,ix.describe()
        assert not job(junk).path
    for i,(codec,fmt) in enumerate([('libvpx','webm'),('libvpx-vp9','webm'),('mpeg4','avi'),('libaom-av1','mkv'),('mpeg2video','mpg'),('mjpeg','avi')]):
        src=generate(samples/f'codec{i}.{fmt}',size='160x128',a=None,duration=1,v=codec)
        disguised=case(f'codec{i}.mp4',src.read_bytes())
        with patch('avc.scan',side_effect=AssertionError('wrong codec route')):
            result=job(disguised)
        assert result.path and len(pixels(result.path))==len(pixels(src)),result.report
    assert not list(dest.glob('.uvcr-*'))
    print('PASS automatic core',flush=True)

def ui(root,preview=None):
    state=root/'queue'
    state.mkdir()
    folder=root/'batch'
    folder.mkdir()
    dest=root/'out'
    dest.mkdir()
    # Many files, including individually malformed inputs at both ends.
    original=generate(folder/'запись 01.mp4',size='160x128',duration=.4,a=None)
    for i in range(2,33):shutil.copyfile(original,folder/f'запись {i:02}.mp4')
    for i in range(8):(folder/f'обрыв {i}.mov').write_bytes(b'')
    before={p:digest(p) for p in folder.iterdir()}
    app=QApplication.instance() or QApplication([])
    app.setStyle('Fusion')
    app.setStyleSheet(STYLE)
    def window():
        w=Launcher(storage=state)
        w.setAttribute(Qt.WA_DontShowOnScreen)
        w.show()
        return w
    w=window()
    try:
        assert w.simple and w.start.text()=='Восстановить всё'
        w.destination(dest)
        w.enqueue([folder])
        assert len(w.rows)==40
        w.start.click()
        wait(app,lambda:w.batch is not None,80)
        w.pause.click()
        assert w.batch.stop.paused
        w.pause.click()
        wait(app,lambda:not w.batch,320)
        print('batch',w.success,len(w.done),flush=True)
        assert w.success==32 and len(w.done)==40
        if preview:w.grab().save(str(preview/'batch.png'))
        successes={row.output:digest(row.output) for row in w.active if row.output}
        assert len(successes)==32
        assert w.retry.isVisible()
        w.retry.click()
        wait(app,lambda:not w.batch)
        assert len(w.done)==8 and not w.success
        assert all(digest(p)==sha for p,sha in successes.items())
        prev=Preview(w,next(iter(successes)))
        wait(app,lambda:prev.total>0,15)
        prev.stop()
        prev.deleteLater()
        w.close()
        w=window()
        w.restore.click()
        wait(app,lambda:not w.pending)
        assert len(w.rows)==40 and sum(bool(row.output) for row in w.rows.values())==32
        w.expert.click()
        assert not w.simple and w.panes.isVisible()
        w.expert.click()
        w.reset()
        w.enqueue([original])
        wait(app,lambda:not w.pending and w.devices is not None)
        w.start.click()
        w.pause.click()
        w.cancel.click()
        wait(app,lambda:not w.batch)
        assert all(digest(p)==sha for p,sha in before.items())
        print('PASS simple UI',flush=True)
    finally:
        w.abort()
        wait(app,lambda:not w.batch)
        w.close()

if __name__=='__main__':
    with tempfile.TemporaryDirectory(prefix='uvcr-smart-') as name:
        if '--ui' in sys.argv:ui(Path(name),Path(sys.argv[2]) if len(sys.argv)>2 else None)
        else:core(Path(name))
