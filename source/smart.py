"""Offline automatic routing and local, parameter-only catalog."""
from pathlib import Path
import collections, json, os, threading, time, tempfile, hashlib, re
import engine as e
import repair as r
import avc, salvage, deep

VIDEO=set('mp4 mkv avi mov webm flv wmv mpeg mpg m4v ts mts m2ts 3gp mxf vob ogv divx asf rm rmvb f4v 3g2 h264 h265 hevc dv y4m mpeg2 m2v av1 mjpg mjpeg m4a 264 265'.split())
FRAMES='Восстановлены отдельные кадры'
SOUND='Восстановлен только звук'
PHRASES={r.OK:'Видео восстановлено',r.PART:'Видео восстановлено частично',r.FAIL:'Доступными методами восстановить воспроизводимое видео не удалось',r.REF:'Для следующей попытки может помочь исправное видео, записанное на том же устройстве'}

def phrase(value):
    if value.path and value.path.suffix.lower()=='.m4a':return SOUND
    return PHRASES.get(value.status,value.status)

def summary(value):
    lines=[phrase(value)]
    if value.path:
        lines.append('Сохранено в папке '+str(value.path.parent))
        counts=re.findall(r'Кадров декодировано — (\d+)',value.report)
        if counts and value.path.suffix=='.mp4':lines.append('Проверено кадров — '+counts[-1]+'.')
        if value.status==r.PART and value.path.suffix=='.mp4':
            lines.append('Проверьте изображение и звук. Часть записи могла быть утрачена.')
    if any(v in value.report for v in ('приблизительн','исходные метки','Исходные метки','условная шкала')):
        lines.append('Скорость воспроизведения приблизительная.')
    if 'Мало места' in value.report:lines.append('Недостаточно места. Выберите другую папку.')
    if 'лимит' in value.report.lower():lines.append('В ходе поиска действовали ограничения ресурсов.')
    lines.append('Оригинал сохранён без изменений.')
    return '\n'.join(lines)

def state_dir():
    # Separate from installation and deliverable archive.
    base=e.local(Path(os.environ['LOCALAPPDATA']))
    root=base/'UniversalVideoConverterRepair'
    root.mkdir(exist_ok=True)
    return e.local(root)

def load(root,name,default):
    try:
        p=e.local(root/name)
        if p.stat().st_size<=4*1024**2:
            data=json.loads(p.read_bytes())
            if type(data)==type(default):return data
    except (OSError,e.Failure,ValueError,TypeError,RecursionError):pass
    return default

def store(root,name,data):
    if not root:return
    e.local(root)
    with tempfile.NamedTemporaryFile(dir=root,delete=False) as f:
        f.write(json.dumps(data,ensure_ascii=False).encode())
    try:os.replace(f.name,root/name)
    finally:Path(f.name).unlink(missing_ok=True)

def files(folder,limit=500):
    # Direct children only. Read a small header to include renamed media.
    base=e.local(folder)
    for i,p in enumerate(base.iterdir()):
        if i>=max(4000,limit*4) or limit<=0:break
        try:
            if '_repaired' in p.stem.lower() or not e.local(p).is_file():continue
            if p.suffix.lower()[1:] not in VIDEO:
                with p.open('rb') as f:h=f.read(576)
                if (h[4:8] not in (b'ftyp',b'mdat',b'moov',b'styp',b'moof') and
                    not h.startswith((b'RIFF',b'\x1aE\xdf\xa3',b'FLV',b'\0\0\1',b'\0\0\0\1',b'0&\xb2u')) and
                    not any(h[j::s][:3]==b'GGG' for j,s in ((0,188),(4,192)))):continue
            yield p
            limit-=1
        except (OSError,e.Failure):continue

class Control(threading.Event):
    """Cancellation is immediate. Pause at a safe boundary, never block pipe readers."""
    def __init__(self):
        super().__init__()
        self.paused=False
    def boundary(self):
        while self.paused and not self.wait(.15):pass
        e.check(self)

def traits(path,stop):
    with path.open('rb') as f:
        code,out,_=e.call([e.PROBE,'-v','error','-show_entries',
          'format=format_name:format_tags=make,model,com.apple.quicktime.make,com.apple.quicktime.model,major_brand:stream=codec_type,sample_rate,channels,profile',
          '-of','json',*e.INPUT],stop,15,f)
    info={} if code else json.loads(out)
    fmt=info.get('format',{})
    tags=fmt.get('tags',{})
    device=tuple(str(tags[k]) for k in sorted(tags) if k!='major_brand')
    return dict(device=hashlib.sha256(str(device).encode()).hexdigest() if device else '',
        container=fmt.get('format_name','').split(',')[0],brand=tags.get('major_brand',''),
        audio=[(s.get('sample_rate',''),s.get('channels')) for s in info.get('streams',[]) if s.get('codec_type')=='audio'])

def config_key(record):
    return record['s'],record['p']

class Pool:
    def __init__(self,paths=(),chosen=None,folder=None,root=None,near=True):
        self.paths=list(paths)
        self.chosen=deep.refs(chosen)
        self.folder=folder
        self.root=root
        self.near=near
        self.media={}
        self.groups=collections.defaultdict(list)
        self.seen={}
        self.library={}
        self.errors=[]
        if root:
            for row in load(root,'profiles.json',[])[:96]:
                try:
                    c=tuple(bytes.fromhex(t) for t in config_key(row))
                    avc.config(*c)
                    self.library[c]=dict(s=c[0].hex(),p=c[1].hex())
                except (KeyError,ValueError,TypeError):continue

    def metadata(self,path,stop):
        if path not in self.media:
            try:
                m=e.probe(path,stop)
                self.media[path]=m
                self.groups[m.video,m.width,m.height,m.audio].append(path)
            except (OSError,e.Failure,ValueError):self.media[path]=None
        return self.media[path]

    def prepare(self,stop):
        for path in self.paths:
            if hasattr(stop,"boundary"):stop.boundary()
            e.check(stop)
            self.metadata(path,stop)
        for path in self.chosen:
            self.read(path,stop,True)

    def read(self,path,stop,remember=False):
        if path in self.seen:return self.seen[path]
        try:
            m=self.metadata(path,stop)
            if not m or m.video not in ('h264','hevc'):return None
            with path.open('rb') as f:
                code,out,err=e.call([e.FF,'-v','error','-nostdin','-xerror','-err_detect','explode','-threads','2',
                                  *e.INPUT,'-map',f'0:{m.index}','-frames:v','12','-progress','pipe:1',*r.NULL],stop,24,f)
            if code or err.strip() or not re.search(rb'frame=[1-9]',out):return None
            t=traits(path,stop)
            if t['container']!='mov':return None
            ev=salvage.inspect(path,stop)
            cfg=None
            if m.video=='h264':
                cfg=tuple(ev.params['h264'][k] for k in (7,8))
                meta=avc.config(*cfg)
                if (meta['width'],meta['height'])!=(m.width,m.height):return None
                if remember and self.root:
                    self.library[cfg]=dict(s=cfg[0].hex(),p=cfg[1].hex())
                    while len(self.library)>96:self.library.pop(next(iter(self.library)))
                    try:store(self.root,'profiles.json',list(self.library.values()))
                    except (OSError,e.Failure):self.errors.append('Библиотека недоступна для записи.')
            self.seen[path]=(m,t,cfg)
            return self.seen[path]
        except (OSError,e.Failure,ValueError,KeyError,IndexError):return None

    def search(self,path,codec,known,rate,stop,notify,log):
        notify('Сравнение с исправными записями',.44)
        try:
            source=traits(path,stop)
        except (OSError,e.Failure,ValueError):source={}
        with path.open('rb') as f:
            h=f.read(16)
            if h[4:8]==b'ftyp':source.update(brand=h[8:12].decode('ascii','ignore'),container='mov')
        ordered=self.chosen.copy()
        for (c,w,y,a),items in sorted(self.groups.items(),key=lambda z:not (known and z[0][1:3]==(known['width'],known['height']))):
            if c==codec:ordered.extend(items)
        for base in (self.folder,path.parent if self.near else None):
            if base:
                try:ordered.extend(files(base,48))
                except (e.Failure,OSError):log.append('Каталог образцов недоступен.')
        ranked=[]
        source_meta=self.media.get(path)
        start=time.monotonic()
        for i,p in enumerate(dict.fromkeys(ordered)):
            if i>=96 or time.monotonic()-start>90:break
            e.check(stop)
            if p==path:continue
            if not self.metadata(p,stop) or self.media[p].video!=codec:continue
            item=self.read(p,stop,p in self.paths or p in self.chosen)
            if not item:continue
            m,t,cfg=item
            if m.video!=codec:continue
            points=3 if p in self.chosen else 0
            for key,bonus in (('device',20),('brand',4),('container',2),('audio',5)):
                if source.get(key) and source[key]==t.get(key):points+=bonus
            if rate and abs(rate-m.fps)<.05:points+=1
            if source_meta and source_meta.audio==m.audio:points+=3
            if known and cfg:
                meta=avc.config(*cfg)
                points+=sum(4 for k in ('width','height','profile','pid','sid','cabac','frame_bits','poc_bits') if meta[k]==known[k])
            ranked.append((points,p,cfg))
        ranked.sort(key=lambda t:-t[0])
        selected=[]
        params=set()
        for points,p,cfg in ranked:
            if cfg and cfg in params and p not in self.chosen:continue
            selected.append(p)
            params.add(cfg)
            if len(selected)>=12:break
        log.extend(self.errors)
        log.append(f'Читаемых образцов того же кодека — {len(ranked)}. На пробу передано — {len(selected)}. Неизвестные признаки не влияют на порядок.')
        return selected,[c for c in reversed(self.library) if c not in params][:12] if codec=='h264' else []

def report(path,folder,value):
    try:
        dest=e.local(folder or path.parent)
        e.space(dest)
        with tempfile.TemporaryDirectory(prefix='.uvcr-report-',dir=dest) as tmp:
            file=Path(tmp)/'summary.txt'
            file.write_text(summary(value),encoding='utf-8-sig')
            value.note=e.publish(file,dest,path.stem+'_repaired_отчёт')
    except (OSError,e.Failure) as exc:value.report+='\nНе удалось записать отчёт. '+str(exc)
    return value

def frames_only(path,dest,stop,notify,log):
    # Decode intra pictures independently. Reject black frames, failed seeks and empty PNGs.
    try:m=e.probe(path,stop)
    except (OSError,e.Failure):return None
    outputs=[]
    with tempfile.TemporaryDirectory(prefix='.uvcr-frames-',dir=dest) as d:
        for i,t in enumerate(avc.spread(max(1,round(m.duration)),12)):
            notify('Поиск уцелевших снимков',.96)
            p=Path(d)/f'frame-{i}.png'
            with path.open('rb') as f:
                rc=r.stream([*r.FF,'-xerror','-err_detect','explode','-skip_frame','nokey','-ss',str(t),*e.INPUT,
                    '-map',f'0:{m.index}','-frames:v','1','-threads','1','-update','1',str(p)],stop,f,Path(d),folder=dest)
            if rc or not p.exists() or not p.stat().st_size:continue
            with p.open('rb') as f:
                rc,out,err=e.call([e.FF,'-v','info','-nostdin','-xerror',*e.INPUT,'-vf',r.BLACK,
                    '-progress','pipe:1',*r.NULL],stop,30,f)
            if rc or b'frame=1' not in out or 'pblack:' in err:continue
            if not outputs:directory=deep.output_dir(dest,path.stem)
            outputs.append(e.publish(p,directory,p.stem))
    if outputs:
        log.append(f'Проверенные снимки — {len(outputs)}. Папка — {directory}')
        return outputs[0]

def process(path,folder,reference,stop,notify,gpu,sync,compat,extras):
    pool=reference if isinstance(reference,Pool) else Pool([path],reference)
    dest=folder or path.parent
    log=[]
    try:
        r.fileinfo(path)
        e.local(dest)
        e.space(dest)
        event=deep.Budget(stop)
        result=deep.recover(path,r.MAXIMUM,folder,pool.chosen,event,notify,gpu,sync,compat,extras,pool)
        if result.path and result.path.suffix=='.mp4':
            if path in pool.paths and pool.root and result.status==r.OK:
                try:pool.read(path,stop,True)
                except e.Cancelled:pass
        else:
            frame=frames_only(path,dest,event,notify,log)
            if frame and not result.path:result=r.Result(FRAMES,result.report,frame)
        if log:result.report+='\n'+'\n'.join(log)
    except (OSError,ValueError,e.Failure,MemoryError) as exc:
        result=r.Result(r.FAIL,str(exc) or 'Недостаточно памяти для обработки.')
    return report(path,folder,result)
