"""Run the normal GUI recovery in an isolated test state and compare independently."""
from pathlib import Path
import tempfile,hashlib,threading,sys,subprocess
import engine as e

def sha(path):
    with path.open('rb') as f:return hashlib.file_digest(f,'sha256').hexdigest()

def workflow(app,window_class,path,dest):
    from PySide6.QtCore import QTimer,Qt
    import repair as r
    try:
        e.local(path)
        e.local(dest)
        if not path.is_file() or not dest.is_dir():return 20
        original=sha(path)
    except Exception:return 21
    with tempfile.TemporaryDirectory(dir=dest,prefix='.verification-') as name:
        w=window_class(storage=Path(name))
        w.setAttribute(Qt.WA_DontShowOnScreen)
        w.show()
        w.near.setChecked(False)
        w.destination(dest)
        w.enqueue([path])
        if not w.simple or not w.rows:
            w.close()
            return 22
        timer=QTimer()
        timer.setInterval(250)
        def done():
            if w.batch or not getattr(w,'done',None):return
            timer.stop()
            item=w.active[0].diagnostic
            try:
                with (dest/'verification.txt').open('x',encoding='utf-8-sig') as file:file.write(item.report)
                if sha(path)!=original:app.exit(23)
                elif item.path and item.path.suffix=='.mp4' and item.status in (r.OK,r.PART):app.exit(0)
                else:app.exit(24)
            except Exception:app.exit(25)
        timer.timeout.connect(done)
        timer.start()
        w.start.click()
        try:return app.exec()
        finally:
            w.abort()
            if w.batch:w.batch.wait()
            w.stop_scanner()
            w.close()

def payload(p):
    """Fingerprint compressed slices and audio in decode order, ignoring the container tables."""
    import avc
    hashes=[hashlib.sha256(),hashlib.sha256()]
    counts=[0,0]
    with e.local(p).open('rb') as f:
        def packet(line):
            if not line or not line[0].isdigit():return
            idx,size,pos=map(int,line.split(',')[:3])
            if idx not in (0,1) or size>24*1024**2:raise ValueError('Неожиданный пакет')
            f.seek(pos)
            pkt=f.read(size)
            if len(pkt)!=size:raise ValueError('Обрыв пакета')
            if idx==0:
                while pkt:
                    n=avc.integer(pkt,0)
                    if not 0<n<=len(pkt)-4:raise ValueError('Нет AVCC')
                    if pkt[4]&31 in (1,5):
                        hashes[0].update(pkt[:4+n])
                        counts[0]+=1
                    pkt=pkt[4+n:]
            else:
                hashes[1].update(size.to_bytes(4,'big')+pkt)
                counts[1]+=1
        import repair
        with p.open('rb') as src:
            code=repair.stream([e.PROBE,'-v','error','-show_packets','-show_entries','packet=stream_index,size,pos',
                                '-of','csv=p=0',*e.INPUT],threading.Event(),src,out=packet)
            if code or not counts[0]:raise ValueError('Нет проверяемых пакетов')
    return counts,[h.hexdigest() for h in hashes]

if __name__=='__main__':
    import salvage
    before,after=map(Path,sys.argv[1:3])
    a,b=payload(before),payload(after)
    st=threading.Event()
    headers=[salvage.inspect(p,st).params['h264'] for p in (before,after)]
    print('Пакеты',a[0],b[0],'содержимое',a==b,'заголовки',headers[0]==headers[1],'весь файл',sha(before)==sha(after))
    sys.exit(0 if a==b and headers[0] and headers[0]==headers[1] else 1)
