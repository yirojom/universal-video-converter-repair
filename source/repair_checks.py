"""Integration checks using only synthetic recordings and damaged copies."""
import hashlib
import threading
import time
import tempfile
from pathlib import Path
from checks import ff,generate
import repair as r
import engine as e

stop=threading.Event()
def sha(p):
    return hashlib.sha256(p.read_bytes()).digest()

def examples(d):
    original=generate(d/'Образец [1] & 2.mp4',duration=4)
    video=generate(d/'Запись.mp4',duration=3)
    ff('-i',original,'-c:v','libx264','-c:a','aac',d/'Эталон.mov')
    files={}
    for ext,v,a in [('mpg','mpeg2video','mp2'),('mpeg','mpeg1video','mp2'),('avi','mpeg4','mp3'),
                    ('mkv','libx264','aac'),('mov','libx264','aac'),('ts','libx264','aac'),('mts','libx264','ac3')]:
        p=d/f'Исходник.{ext}'
        ff('-i',video,'-c:v',v,'-c:a',a,*(['-f','mpegts'] if ext=='mts' else []),p)
        data=p.read_bytes()
        dest=d/f'Дефект {ext}.{ext}'
        if ext=='avi':
            i=data.rindex(b'idx1')
            data=data[:i]
        elif ext=='mov':
            data=data[:data.rindex(b'moov')-4]
        elif ext=='mpg':
            j=len(data)//2
            data=data[:j]+b'\0'*8192+data[j+8192:]
        elif ext in ('ts','mts'):
            j=len(data)//3
            data=data[:j]+data[j+188*10:]
        else:
            data=data[:int(len(data)*.82)]
        dest.write_bytes(data)
        files[ext]=dest
    data=video.read_bytes()
    broken=d/'Без индекса.mp4'
    broken.write_bytes(data[:data.rindex(b'moov')-4])
    index=data.rindex(b'moov')
    (d/'header.mp4').write_bytes(data[:index]+b'xxxx'+data[index+4:])
    files['mp4']=broken
    ff('-f','lavfi','-i','color=black:s=320x240:r=25:d=2','-c:v','libx264',d/'black.mp4')
    ff('-i',video,'-vf','drawbox=color=black:t=fill:enable=lt(t\\,1)','-c:v','libx264',d/'intro.mp4')
    ff('-i',video,'-itsoffset','0.65','-i',video,'-map','0:v','-map','1:a','-c','copy',d/'offset.mp4')
    ff('-i',video,'-an','-pix_fmt','yuv444p','-c:v','libx264',d/'pix.mkv')
    ff('-i',video,'-vn','-c:a','copy',d/'audio.m4a')
    ff('-i',video,'-an','-c:v','copy',d/'mute.mp4')
    ff('-i',video,'-f','lavfi','-i','anullsrc=d=3','-map','0:v','-map','1:a','-c:v','copy','-c:a','aac',d/'silent.mp4')
    bad=d/'trash.mpg'
    bad.write_bytes(b'broken file'*1024)
    return original,video,files

def run(d):
    ref,video,files=examples(d)
    folder=d/'Восстановлено #1 & 2'
    folder.mkdir()
    existing=folder/(files['mpg'].stem+'_repaired.mp4')
    existing.write_bytes(b'untouched')
    before={p:sha(p) for p in d.iterdir() if p.is_file()}
    failures=[]
    def expect(condition,msg):
        if not condition:
            failures.append(msg)
            print('FAIL',msg,flush=True)
    def job(p,mode,reference=None):
        x=r.process(p,mode,folder,reference,stop)
        print(p.name,mode,x.status,x.path.name if x.path else '',flush=True)
        print(x.report,flush=True)
        if x.path and x.path.suffix=='.mp4':
            expect(r.analyze(x.path,stop).usable,'verification '+p.name)
            ff('-i',x.path,'-f','null','-')
        return x
    for mode in (0,1,2):
        x=job(files['mpg'],mode)
        if mode:
            expect(x.path is not None and x.status==r.PART,'damaged mpg '+str(mode))
    for ext,p in files.items():
        if ext=='mpg':
            continue
        if ext in ('mp4','mov'):
            expect(job(p,1).status==r.REF,'reference '+ext)
        x=job(p,2,ref if ext=='mp4' else d/'Эталон.mov' if ext=='mov' else None)
        expect(x.path is not None and x.path.suffix=='.mp4','repair '+ext)
    expect(job(video,0).status==r.OK,'lossless')
    expect(job(d/'header.mp4',0).path is not None,'moov header')
    expect(job(d/'black.mp4',2).status==r.FAIL,'black')
    expect(job(d/'intro.mp4',1).path is not None,'intro')
    expect(job(d/'trash.mpg',2).status==r.FAIL,'random')
    x=job(d/'offset.mp4',1)
    expect(x.path and not r.analyze(x.path,stop).sync,'sync')
    x=job(d/'pix.mkv',1)
    expect(x.path and r.analyze(x.path,stop).pix=='yuv420p','pix')
    x=job(d/'audio.m4a',2)
    expect(x.path and x.path.suffix=='.m4a' and x.status==r.PART,'audio only')
    expect('отсутствует' in job(d/'mute.mp4',-1).report,'mute')
    expect('тишин' in job(d/'silent.mp4',-1).report,'silent')
    cancel=threading.Event()
    def notify(s,p):
        if p>=.25:
            cancel.set()
    try:
        r.process(video,2,folder,None,cancel,notify)
        failures.append('cancel')
    except e.Cancelled:
        pass
    expect(all(sha(p)==s for p,s in before.items()),'hashes')
    expect(existing.read_bytes()==b'untouched','existing')
    expect(not list(folder.glob('.uvcr-work-*')),'temp')
    assert not failures,failures
    print('PASS repair',len(before),'unchanged inputs',flush=True)

if __name__=='__main__':
    with tempfile.TemporaryDirectory(prefix='uvcr-test-') as name:
        run(Path(name))
