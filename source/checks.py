"""Integration checks in a new private temp folder. No user media or network required."""
import hashlib
import json
import re
import socket
import subprocess as sp
import tempfile
import threading
import time
from pathlib import Path
from unittest.mock import patch

from PySide6.QtCore import QMimeData, QPoint, QPointF, QUrl, Qt
from PySide6.QtGui import QDragEnterEvent, QDropEvent
from main import Window, QApplication, STYLE
import engine as e

STOP=threading.Event()
def ff(*args, verbose=False):
    return sp.run([e.FF,'-v','info' if verbose else 'error','-nostdin','-xerror',*map(str,args)],
                  check=True,stdout=sp.PIPE,stderr=sp.PIPE,timeout=100,creationflags=sp.CREATE_NO_WINDOW,
                  env=e.ENV).stderr.decode('utf8','replace')

def data(path):
    return json.loads(sp.check_output([e.PROBE,'-v','error','-show_streams','-of','json',str(path)]))['streams']

def generate(p,v='libx264',a='aac',size='640x360',duration=2,extra=()):
    cmd=['-f','lavfi','-i',f'testsrc2=size={size}:rate=25:duration={duration}']
    if a:
        cmd+=['-f','lavfi','-i',f'sine=frequency=997:sample_rate=48000:duration={duration}','-c:a',a]
    ff(*cmd,'-c:v',v,'-threads','3',*extra,p)
    return p

def digest(p):
    return hashlib.sha256(p.read_bytes()).digest()

def frame_times(p):
    output=sp.check_output([e.PROBE,'-v','error','-select_streams','v:0','-show_entries',
                            'frame=best_effort_timestamp_time','-of','json',str(p)])
    ts=[float(f['best_effort_timestamp_time']) for f in json.loads(output)['frames']]
    return [t-ts[0] for t in ts]

def wait_until(fn,deadline=70):
    start=time.monotonic()
    while not fn():
        app.processEvents()
        if time.monotonic()-start>deadline:
            raise TimeoutError('GUI timeout')
        time.sleep(.015)
    app.processEvents()

def run(d,w):
    wait_until(lambda:w.devices is not None)
    print('Hardware',w.devices,flush=True)
    inputs=[]
    for ext,v,a in [('mkv','libx264','aac'),('avi','mpeg4','mp3'),('mov','libx264','aac'),
                    ('webm','libvpx-vp9','libopus'),('flv','flv','mp3'),('wmv','wmv2','wmav2'),
                    ('mpeg','mpeg2video','mp2'),('mpg','mpeg1video','mp2'),('m4v','libx264','aac'),
                    ('ts','libx264','aac'),('mts','libx264','ac3'),('3gp','mpeg4','aac'),
                    ('mp4','libx264','aac')]:
        p=d/f'Тест №1 & (50%) [видео] #! {ext}.{ext}'
        generate(p,v,a,extra={'mts':['-f','mpegts'],'m4v':['-f','mp4']}.get(ext,[]))
        inputs.append(p)
    bad=d/'пустой.mkv'
    bad.write_bytes(b'broken data\x00'*300)
    # This local manifest may not open any subordinate URL.
    manifest=d/'поток.m3u8'
    manifest.write_text('#EXTM3U\n#EXT-X-TARGETDURATION:2\n#EXTINF:2,\nfile:unavailable.ts\n#EXT-X-ENDLIST\n')
    for p in (bad,manifest):
        try:
            e.probe(p,STOP)
        except e.Failure:
            pass
        else:
            raise AssertionError('Invalid input accepted')
    for s in (r'\\server\share\file.ts', 'https://invalid.invalid/test',r'C:\local.mp4:alternate'):
        try:
            e.local(s)
        except e.Failure:
            pass
        else:
            raise AssertionError('Not a local file')
    before={p:digest(p) for p in inputs}
    out=d/'Результат + тест & 100%'
    out.mkdir()
    existing=out/(inputs[0].stem+'.mp4')
    existing.write_bytes(b'Do not overwrite!')
    mime=QMimeData()
    mime.setUrls([QUrl.fromLocalFile(str(p)) for p in inputs+[bad,inputs[0]]])
    drag=QDragEnterEvent(QPointF(10,10),Qt.CopyAction,mime,Qt.LeftButton,Qt.NoModifier)
    w.dragEnterEvent(drag)
    drop=QDropEvent(QPointF(10,10),Qt.CopyAction,mime,Qt.LeftButton,Qt.NoModifier)
    w.dropEvent(drop)
    assert drag.isAccepted() and drop.isAccepted() and len(w.rows)==len(inputs)+1
    w.destination(out)
    wait_until(lambda:not w.pending)
    for r in w.rows.values():
        print('Scan',r.path.suffix,r.media.video if r.media else r.status.toolTip(),flush=True)
        assert bool(r.media)==(r.path!=bad)
    assert w.start.isEnabled()
    w.start.click()
    assert w.batch
    wait_until(lambda:not w.batch,150)
    assert w.success==len(inputs),[(r.path.name,r.status.toolTip()) for r in w.active if not r.output]
    sync=[]
    for r in w.active:
        m=e.probe(r.output,STOP)
        assert (m.video,m.audio,m.width,m.height)==('h264',('aac',),640,360),m
        original,converted=frame_times(r.path),frame_times(r.output)
        delta=max(abs(a-b) for a,b in zip(original,converted))
        print('Frames',r.path.suffix,len(original),len(converted),delta,m.fps,r.status.toolTip().splitlines()[0])
        assert len(original)==len(converted) and delta<.002
        ff('-i',r.output,'-f','null','-')
        v,a=data(r.output)
        sync.append(max(abs(float(v[t])-float(a[t])) for t in ('start_time','duration')))
        assert abs(float(v['duration'])-2)<.15
    print('Batch',len(inputs),'max audio/video start or duration delta',max(sync),flush=True)
    assert max(sync)<.2 and existing.read_bytes()==b'Do not overwrite!'
    assert w.active[0].output.name.endswith(' (2).mp4')
    ref=inputs[0]
    log=ff('-i',ref,'-i',w.active[0].output,'-lavfi','[0:v][1:v]ssim','-an','-f','null','-',verbose=True)
    ssim=float(re.search(r'All:([0-9.]+)',log).group(1))
    print('SSIM',ssim,flush=True)
    assert ssim>.9
    def conv(p,opts,available=None,target=out):
        result=e.convert(e.probe(p,STOP),opts,target,w.devices if available is None else available,
                         STOP,lambda *_:None,lambda *_:None)
        print('Converted',result[1],result[0].name,flush=True)
        return result
    copied,_=conv(inputs[-1],e.Options(quality=0),target=d)
    def streamhash(p):
        return sp.check_output([e.FF,'-v','error','-i',str(p),'-map','0:v','-map','0:a','-c','copy',
                                '-f','streamhash','-hash','sha256','-'])
    assert streamhash(copied)==streamhash(inputs[-1])
    print('Video and audio packets identical after copy')
    portrait=generate(d/'Портрет.mkv',size='360x640',a=None)
    hevc,mode=conv(portrait,e.Options('hevc',1,(1280,720),'30'))
    m=e.probe(hevc,STOP)
    assert (m.video,m.audio,m.width,m.height,m.fps)==('hevc',(),720,1280,30),m
    sw,_=conv(ref,e.Options('hevc',4,device='cpu'))
    assert e.probe(sw,STOP).video=='hevc'
    other=next((x for x in ('amf','qsv','nvenc') if x not in w.devices['h264']),None)
    if other:
        soft,mode=conv(ref,e.Options(quality=3,device=other),{'h264':[other]})
        assert 'резерв' in mode and e.probe(soft,STOP).video=='h264'
    two=d/'Две дорожки.mkv'
    ff('-i',ref,'-map','0:v','-map','0:a','-map','0:a','-c','copy',two)
    dual,_=conv(two,e.Options(device='cpu'))
    assert len(e.probe(dual,STOP).audio)==2
    delayed=d/'Задержка.mp4'
    ff('-i',ref,'-itsoffset','0.35','-i',ref,'-map','0:v','-map','1:a','-c','copy',delayed)
    encoded,_=conv(delayed,e.Options())
    def offset(p):
        v,a=data(p)
        return float(a['start_time'])-float(v['start_time'])
    print('Audio offset',offset(delayed),offset(encoded))
    assert abs(offset(delayed)-offset(encoded))<.04
    w.reset()
    w.enqueue([ref,inputs[4]])
    wait_until(lambda:not w.pending)
    assert w.tip.isCheckable()
    w.tip.click()
    assert w.tip.isChecked()
    w.start.click()
    wait_until(lambda:not w.batch)
    assert w.success==2 and 'Без перекодирования' in w.active[0].status.toolTip()
    assert e.probe(w.active[1].output,STOP).video=='h264'
    print('Mixed batch OK')
    with patch('engine.shutil.disk_usage',return_value=type('Disk',(),{'free':1})()):
        try:
            conv(ref,e.Options())
        except e.Failure as exc:
            assert 'места' in str(exc)
        else:
            raise AssertionError('Disk space')
    w.reset()
    long=generate(d/'Отмена.mkv',size='1280x720',duration=12,extra=['-preset','ultrafast'])
    w.enqueue([long,ref])
    wait_until(lambda:not w.pending)
    assert w.tip.isVisible()
    w.tip.click()
    assert not w.codec.isEnabled()
    w.quality.setCurrentIndex(1)
    w.gpu.setCurrentIndex(4)
    w.codec.setCurrentIndex(1)
    w.start.click()
    wait_until(lambda:w.progress.value()>0 or not w.batch)
    assert w.batch and '×' in w.metrics.raw,w.metrics.raw
    print('Live progress',w.progress.value(),w.metrics.raw)
    start=time.monotonic()
    w.cancel.click()
    wait_until(lambda:not w.batch)
    print('Cancel seconds',time.monotonic()-start)
    assert all(r.status.text()=='Отменено' for r in w.active)
    assert not list(out.glob('.uvc-*')) and not (out/'Отмена.mp4').exists()
    assert all(digest(p)==h for p,h in before.items())
    print('PASS',flush=True)

if __name__=='__main__':
    app=QApplication([])
    app.setStyle('Fusion')
    app.setStyleSheet(STYLE)
    with tempfile.TemporaryDirectory(prefix='uvc-') as tmp, patch.object(socket,'socket',side_effect=AssertionError('Network')):
        window=Window()
        window.setAttribute(Qt.WA_DontShowOnScreen)
        window.show()
        try:
            run(Path(tmp),window)
        except sp.CalledProcessError as exc:
            print(exc.stderr)
            raise
        finally:
            window.abort()
            wait_until(lambda:not window.batch)
            window.close()
