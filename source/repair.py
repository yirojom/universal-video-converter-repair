"""Read-only media audit and staged reconstruction. Windows, Python 3.14."""
from __future__ import annotations
import json
import os
import re
import stat
import subprocess as sp
import tempfile
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
import engine as e
import salvage
import adaptive

OK='Восстановлено'
PART='Частично восстановлено'
FAIL='Восстановление невозможно'
REF='Для следующей попытки можно указать эталон'
AUTO=3
MAXIMUM=4
MODES=('Быстрое восстановление','Стандартный','Глубокое восстановление','Авто · базовый','Максимальный · эксперимент','Полный автоматический')
SMART=5
UNTRUNC=e.BIN/'untrunc'/'untrunc.exe'
MOV={'.mp4','.mov','.3gp','.m4v','.3g2','.qt'}
CPU=str(min(4,max(1,(os.cpu_count() or 4)//2)))
FF=[e.FF,'-hide_banner','-nostdin','-n','-loglevel','level+info','-nostats',
    '-filter_threads','2','-progress','pipe:1','-stats_period','0.4','-threads',CPU]
SW=['-hwaccel','none']
NULL=['-f','null','-']
BAD=re.compile(r'corrupt|invalid (?:nal|data|frame|packet|mb|level|header)|missing picture|error (?:while|decod|conceal)|concealing \d+|truncat|partial file|premature|damaged|overread|crc mismatch|end of file reached unexpectedly|file ended|decode_slice_header|ac-tex|invalid block',re.I)
TIMES=re.compile(r'non[- ]?monoton|invalid (?:dts|pts)|timestamp discontinuity|timestamps are unset|out of order|dts .* invalid',re.I)
INDEX=re.compile(r'index .*?(?:broken|invalid|corrupt|missing)|invalid index|failed to read index|index entry.*invalid|seek failed',re.I)

def noop(*args):
    pass


def stream(cmd,stop,src=None,cwd=None,out=noop,err=noop,timeout=180,folder=None):
    """Two bounded pipe readers. Time without output, not video length, controls the watchdog."""
    e.check(stop)
    env=e.ENV.copy()
    if cwd:
        env.update(TEMP=str(cwd),TMP=str(cwd),TMPDIR=str(cwd))
    last=[time.monotonic()]
    problems=[]
    messages=[]
    def reader(pipe,callback):
        try:
            while raw:=pipe.readline(65536):
                last[0]=time.monotonic()
                line=raw.decode('utf-8','replace').strip()
                if pipe is proc.stderr and len(messages)<6 and (BAD.search(line) or TIMES.search(line) or INDEX.search(line) or '[error]' in line or '[fatal]' in line):
                    messages.append(line[:260])
                callback(line)
        except Exception as exc:
            problems.append(exc)
    with sp.Popen(cmd,stdin=src if src else sp.DEVNULL,stdout=sp.PIPE,stderr=sp.PIPE,
                  creationflags=sp.CREATE_NO_WINDOW|sp.BELOW_NORMAL_PRIORITY_CLASS,
                  shell=False,env=env,cwd=cwd) as proc:
        e.memory_limit(proc)
        threads=[threading.Thread(target=reader,args=args,daemon=True)
                 for args in ((proc.stdout,out),(proc.stderr,err))]
        for t in threads:
            t.start()
        disk=0
        try:
            while proc.poll() is None:
                e.check(stop)
                if problems:
                    raise problems[0]
                now=time.monotonic()
                if now-last[0]>timeout:
                    raise e.Failure('Операция остановлена из-за отсутствия ответа.')
                if folder and now-disk>=.75:
                    e.space(folder)
                    disk=now
                stop.wait(.055)
        finally:
            e.kill(proc)
            for t in threads:
                t.join()
        adaptive.record(cmd,proc.returncode,'\n'.join(messages))
        if problems:
            raise problems[0]
        e.check(stop)
        return proc.returncode


def fileinfo(path):
    p=e.local(path)
    st=p.stat()
    if not stat.S_ISREG(st.st_mode) or not st.st_size:
        raise e.Failure('Файл пуст или недоступен.')
    return st.st_size,st.st_mtime_ns


@dataclass
class Track:
    first: float=float('inf')
    end: float=float('-inf')
    last: float|None=None
    count: int=0
    missing: int=0
    jumps: int=0
    broken: int=0
    @property
    def length(self):
        return max(0,self.end-self.first)

    def packet(self,pts,dts,duration,flags):
        self.count+=1
        if 'C' in flags:
            self.broken+=1
        if pts=='N/A' and dts=='N/A':
            self.missing+=1
            return
        if dts!='N/A':
            now=float(dts)
            if self.last is not None and (now<self.last-.00001 or now-self.last>max(2,duration*12)):
                self.jumps+=1
            self.last=now
        value=float(pts if pts!='N/A' else dts)
        self.first=min(self.first,value)
        self.end=max(self.end,value+duration)


@dataclass
class Audit:
    path: Path
    media: e.Media|None=None
    issues: list=field(default_factory=list)
    notes: list=field(default_factory=list)
    tracks: dict=field(default_factory=dict)
    audio_ids: list=field(default_factory=list)
    frames: int=0
    expected: int=0
    black: int=0
    samples: int=0
    audible: bool=False
    errors: int=0
    timebad: bool=False
    badindex: bool=False
    truncated: bool=False
    needref: bool=False
    has_mdat: bool=False
    atom_offset: int|None=None
    seek: bool=False
    mismatch: bool=False
    sync: bool=False
    incompatible: bool=False
    pix: str=''
    fmt: str=''
    start: float=0
    video_count: int=0
    declared: float=0
    incomplete: bool=False
    freezes: int=0
    block_scores: list=field(default_factory=list)
    suspicious: bool=False
    bad_tags: bool=False
    @property
    def picture(self):
        return self.frames>0 and self.frames>self.black

    @property
    def video(self):
        return self.tracks.get(self.media.index,Track()) if self.media else Track()

    @property
    def usable(self):
        return bool(self.media and self.picture and self.seek and self.media.duration>0
                    and not self.errors and not self.timebad and not self.mismatch and not self.incomplete
                    and not self.badindex and not self.truncated and not self.needref
                    and (not self.media.audio or self.samples>0))

    def issue(self,text):
        if text not in self.issues:
            self.issues.append(text)

    def log(self,line):
        if '[info]' in line or '[verbose]' in line:
            return
        if TIMES.search(line):
            self.timebad=True
        elif INDEX.search(line):
            self.badindex=True
        elif BAD.search(line) or '[error]' in line or '[fatal]' in line:
            self.errors+=1
        if re.search('partial file|premature|file ended|truncat',line,re.I):
            self.truncated=True
        if 'moov atom not found' in line.lower():
            self.needref=True

    def summary(self):
        s=[]
        if self.media:
            m=self.media
            s+=[f'{self.fmt} · {m.video.upper()} · {m.width}×{m.height} · {self.pix} · {m.duration:.3f} с',
                f'Кадров декодировано — {self.frames}, из них почти чёрных — {self.black}.',
                f'Аудиодорожек — {len(m.audio)}. '+('Звук обнаружен.' if self.audible else
                    'Декодирована тишина.' if self.samples else 'Звук не подтверждён.'),
                'Перемотка — '+('проверена.' if self.seek else 'не подтверждена.')]
        s.extend('• '+i for i in self.issues)
        if not self.issues:
            s.append('Явных повреждений не обнаружено.')
        return '\n'.join(s+self.notes)


def structure(a,stop):
    p=a.path
    n=p.stat().st_size
    with p.open('rb') as f:
        head=f.read(32)
        if head[:4]==b'RIFF' and head[8:12]==b'AVI ':
            a.fmt='AVI'
            if int.from_bytes(head[4:8],'little')+8>n:
                a.truncated=True
            f.seek(max(0,n-8*1024**2))
            tail=f.read()
            if b'idx1' not in tail and b'ix00' not in tail and b'indx' not in tail:
                f.seek(0)
                if b'indx' not in f.read(1024**2):
                    a.badindex=True
            elif b'idx1' in tail:
                i=tail.rfind(b'idx1')
                size=int.from_bytes(tail[i+4:i+8],'little')
                if not size or size%16 or i+8+size>len(tail):
                    a.badindex=True
            return
        if head[:4]==b'\x1aE\xdf\xa3':
            a.fmt='Matroska'
            f.seek(max(0,n-4*1024**2))
            if b'\x1c\x53\xbb\x6b' not in f.read():
                a.notes.append('В конце контейнера нет заметного индекса Cues. Проверена перемотка.')
            return
        if head[4:8] not in (b'ftyp',b'mdat',b'wide',b'free',b'moov',b'styp',b'moof'):
            f.seek(0)
            probe=f.read(4096)
            if b'\x00\x00\x01\xba' in probe:a.fmt='MPEG'
            elif any(all(probe[j:j+1]==b'G' for j in range(i,i+step*4,step)) for step in (188,192) for i in range(5)):a.fmt='MPEGTS'
            return
        a.fmt='MP4/MOV'
        pos=0
        moov=False
        for i in range(100000):
            if i%500==0:
                e.check(stop)
            if pos>=n:
                break
            f.seek(pos)
            header=f.read(16)
            if len(header)<8:
                a.truncated=True
                break
            length=int.from_bytes(header[:4],'big')
            kind=header[4:8]
            if length==1:
                length=int.from_bytes(header[8:16],'big')
            elif length==0:
                length=n-pos
            if kind==b'mdat' and n-pos>8:
                a.has_mdat=True
            if length<8 or pos+length>n:
                a.truncated=True
                break
            if kind==b'moov':
                moov=length>16
            elif kind!=b'mdat' and header[12:16]==b'mvhd' and length>16:
                # Intact top-level box with a movie header child, but a damaged type.
                a.atom_offset=pos+4
            pos+=length
        a.needref=not moov
        if not a.has_mdat and a.needref:
            f.seek(0)
            a.has_mdat=b'mdat' in f.read(2*1024**2)


def header(a,stop):
    structure(a,stop)
    cols=('format=format_name,start_time,duration:format_tags=encoder,creation_time,title,major_brand:'
          'stream=codec_type,index,pix_fmt,nb_frames,duration:stream_disposition=attached_pic')
    with a.path.open('rb') as f:
        code,raw,err=e.call([e.PROBE,'-v','error','-show_entries',cols,'-of','json',*e.INPUT],stop,45,f)
    if err:
        a.log(err)
    info=json.loads(raw or b'{}') if not code else {}
    fmt=info.get('format',{})
    if fmt:
        a.fmt=fmt.get('format_name','').split(',')[0].upper()
        a.start=e.number(fmt.get('start_time'))
        a.declared=e.number(fmt.get('duration'))
        tags=fmt.get('tags',{})
        if not tags:
            a.notes.append('Описательные метаданные не найдены. Для ряда форматов это нормально.')
        elif any('\ufffd' in str(v) for v in tags.values()):
            a.bad_tags=True
            a.issue('В метаданных есть нечитаемые символы.')
    for s in info.get('streams',[]):
        if s.get('codec_type')=='audio':
            a.audio_ids.append(s['index'])
        if s.get('codec_type')=='video' and not s.get('disposition',{}).get('attached_pic'):
            a.video_count+=1
    try:
        a.media=e.probe(a.path,stop)
    except e.Failure as ex:
        if 'moov' in str(ex).lower() or (a.has_mdat and not a.video_count and not a.audio_ids and a.fmt in ('MOV','MP4/MOV')):
            a.needref=True
        a.issue('Видео не открывается. Повреждены заголовки, отсутствует видеопоток или формат не распознан.')
        if a.audio_ids:
            a.notes.append('Обнаружена аудиодорожка без доступного изображения.')
        return
    m=a.media
    if a.fmt!='MOV':
        a.needref=False
    v=next(s for s in info.get('streams',[]) if s['index']==m.index)
    a.pix=v.get('pix_fmt','не определён')
    a.expected=int(e.number(v.get('nb_frames')))
    if a.pix not in ('yuv420p','yuvj420p'):
        a.incompatible=True
        a.issue('Формат пикселей может не поддерживаться проигрывателем. Для совместимости доступен yuv420p.')
    if m.video!='h264':
        a.incompatible=True
        a.issue('Кодек '+m.video.upper()+' поддерживается не всеми проигрывателями. Возможен чёрный экран.')
    if not m.audio:
        a.notes.append('Звуковая дорожка отсутствует. Это может быть особенностью записи.')
    if not m.duration or not a.declared:
        a.issue('В заголовке не определена длительность.')
    if not m.fps:
        a.issue('Не определена частота кадров.')


def packets(a,stop,tick):
    m=a.media
    a.tracks={i:Track() for i in [m.index,*a.audio_ids]}
    def read(line):
        parts=line.split('|')
        if len(parts)<5 or not parts[0].isdigit():
            return
        idx=int(parts[0])
        tr=a.tracks.get(idx)
        if tr is not None:
            tr.packet(parts[1],parts[2],float(parts[3]) if parts[3]!='N/A' else 0,parts[4])
            if idx==m.index and tr.count%256==0 and m.duration>0:
                tick(min(1,tr.length/m.duration))
    with a.path.open('rb') as f:
        rc=stream([e.PROBE,'-v','level+warning','-show_entries',
                   'packet=stream_index,pts_time,dts_time,duration_time,flags','-of','compact=p=0:nk=1',
                   *e.INPUT],stop,f,out=read,err=a.log)
    if rc:
        a.incomplete=True
    for tr in a.tracks.values():
        if tr.jumps or tr.missing>max(3,tr.count*.2):
            a.timebad=True
        if tr.broken:
            a.errors+=tr.broken
    v=a.video
    if v.length>0:
        durations=[t.length for t in a.tracks.values()]
        if m.duration<=0 or abs(m.duration-max(durations))>max(.55,.02*m.duration):
            a.mismatch=True
        for i in a.audio_ids:
            t=a.tracks[i]
            if t.length and max(abs(t.first-v.first),abs(t.end-v.end))>.25:
                a.sync=True
                a.issue(f'Возможна рассинхронизация дорожки {i}. Сдвиг начала {t.first-v.first:+.3f} с, конца {t.end-v.end:+.3f} с. Возможна авторская задержка.')
    if a.expected and a.fmt=='MOV' and v.count<a.expected:
        a.truncated=True


BLACK='format=yuv420p,blackframe=amount=98:threshold=24,freezedetect=n=-60dB:d=2'
def decode(a,stop,tick):
    m=a.media
    def progress(line):
        if line.startswith('frame='):
            a.frames=max(a.frames,int(e.number(line[6:])))
        elif line.startswith('out_time_us=') and m.duration>0:
            tick(min(1,max(0,e.number(line[12:])/1e6/m.duration)))
    def event(line):
        if 'Parsed_blackframe' in line and 'pblack:' in line:
            a.black+=1
        elif 'Parsed_freezedetect' in line and 'freeze_start:' in line:
            a.freezes+=1
        elif 'Parsed_volumedetect' in line:
            if 'n_samples:' in line:
                a.samples+=int(e.number(line.split('n_samples:')[-1].strip()))
            if 'max_volume:' in line:
                val=line.split('max_volume:')[-1].strip().split()[0]
                if val!='-inf' and float(val)>-90:
                    a.audible=True
        else:
            a.log(line)
    cmd=[*FF,*SW,*e.INPUT,'-map',f'0:{m.index}','-map','0:a?','-vf',BLACK,'-af','volumedetect',
         '-fps_mode','passthrough',*NULL]
    with a.path.open('rb') as f:
        rc=stream(cmd,stop,f,out=progress,err=event)
    if rc:
        a.incomplete=True
        a.issue('Полное программное декодирование не завершилось.')
    if not a.frames:
        a.issue('Не удалось декодировать ни одного видеокадра.')
    elif not a.picture:
        a.issue('Все декодированные кадры почти чёрные. Возможно, так снят оригинал. Искусственное изображение не создаётся.')
    elif a.black:
        a.notes.append('Есть тёмные эпизоды. Сами по себе они не означают повреждение.')
    if m.audio and not a.samples:
        a.issue('Аудиопоток есть, но звук не декодируется.')
    elif a.samples and not a.audible:
        a.issue('В декодированной звуковой дорожке обнаружена тишина.')
    if a.expected and a.fmt=='MOV' and a.frames<a.expected and not a.truncated:
        a.notes.append(f'Заголовок указывает {a.expected} кадров. Разница может быть связана с монтажными списками.')


def seek_test(a,stop):
    m=a.media
    duration=a.video.length or m.duration
    if not a.frames or duration<=0:
        return False
    for fraction in ((.35,.78) if duration>1 else (.3,)):
        target=max(0,duration*fraction-1/max(1,m.fps))
        seen=[]
        def inspect(line):
            if 'Parsed_showinfo' in line and 'pts_time:' in line:
                seen.append(e.number(line.split('pts_time:')[-1].split()[0]))
            if 'Parsed_blockdetect' in line and 'block mean:' in line:
                try:
                    value=float(line.split('block mean:')[-1].strip())
                    if value>=0:
                        a.block_scores.append(value)
                except ValueError:
                    pass
        with a.path.open('rb') as f:
            code=stream([*FF,*SW,'-ss',str(target),'-copyts',*e.INPUT,'-map',f'0:{m.index}',
                         '-frames:v','1','-vf','showinfo=checksum=0,blockdetect=period_min=7:period_max=17',*NULL],stop,f,err=inspect,timeout=45)
        if code or not seen or abs(seen[0]-target-a.start)>max(.5,3/max(1,m.fps)):
            return False
    return True


def gpu_test(a,stop):
    codec={'h264':'h264_cuvid','hevc':'hevc_cuvid','mpeg2video':'mpeg2_cuvid','vp9':'vp9_cuvid',
           'av1':'av1_cuvid'}.get(a.media.video)
    if not codec or not a.picture:
        return
    with a.path.open('rb') as f:
        try:
            rc,out,_=e.call([e.FF,'-v','error','-xerror','-nostdin','-c:v',codec,*e.INPUT,
                             '-map',f'0:{a.media.index}','-frames:v','24','-progress','pipe:1',*NULL],stop,20,f)
        except e.Failure:
            rc,out=1,b''
    if rc or not re.search(rb'frame=[1-9]',out):
        a.issue('Проба декодера NVIDIA не удалась. Программный декодер показывает изображение. Возможна проблема ускорения.')
    else:
        a.notes.append('Короткая проба аппаратного декодера NVIDIA пройдена.')


def analyze(path,stop,notify=noop,gpu=False):
    a=Audit(Path(path))
    fileinfo(a.path)
    notify('Заголовки и структура',0)
    header(a,stop)
    if a.media:
        notify('Проверка PTS и DTS',.05)
        packets(a,stop,lambda f:notify('Проверка PTS и DTS',.05+.2*f))
        notify('Декодирование видео и звука',.25)
        decode(a,stop,lambda f:notify('Декодирование видео и звука',.25+.63*f))
        notify('Проверка перемотки',.89)
        a.seek=seek_test(a,stop)
        if not a.seek:
            a.issue('Точная перемотка не подтверждена. Возможна ошибка индекса или временной шкалы.')
        if a.freezes:
            a.issue(f'Эпизодов неподвижного изображения от 2 с — {a.freezes}. Возможна статичная сцена.')
        if a.block_scores and min(a.block_scores)>80:
            a.suspicious=True
            a.issue('На контрольных кадрах выраженная блочная структура. Возможны артефакты, проверьте изображение.')
        elif a.block_scores:
            a.notes.append('На проверенных позициях сильная блочность не выявлена.')
        if gpu:
            notify('Проверка аппаратного декодера',.97)
            gpu_test(a,stop)
    if a.needref:
        a.issue('Атом moov отсутствует или повреждён.'+(' Найден вложенный заголовок mvhd.' if a.atom_offset is not None
                else ' Данные mdat найдены. В режиме «Авто» будет выполнен поиск потоков.' if a.has_mdat else ' Нужен поиск уцелевших данных.'))
    if a.errors:
        a.issue(f'Повреждения пакетов или ошибки декодирования. Сигналов — {a.errors}. Это не число потерянных кадров.')
    if a.truncated:
        a.issue('Признаки незавершённой записи или обрыва данных.')
    if a.badindex:
        a.issue('Индекс контейнера отсутствует или повреждён.')
    if a.timebad:
        a.issue('Пропуски или нарушения порядка временных меток PTS/DTS.')
    if a.mismatch:
        a.issue('Длительность в заголовке расходится с временной шкалой пакетов.')
    notify('Анализ завершён',1)
    return a



@dataclass
class Result:
    status: str
    report: str
    path: Path|None=None


def copy_local(path,target,stop,notify):
    length,_=fileinfo(path)
    with path.open('rb') as src, target.open('xb') as dest:
        done=0
        while data:=src.read(2*1024**2):
            e.check(stop)
            e.space(target.parent,len(data))
            dest.write(data)
            done+=len(data)
            notify(done/length)


def recover_atoms(path,reference,work,deep,stop,notify,log,evidence):
    if reference is None or not UNTRUNC.is_file():
        return None
    fileinfo(reference)
    if path.samefile(reference):
        log.append('Эталон совпадает с повреждённым файлом.')
        return None
    notify('Проверка эталона',.81)
    try:
        ref=analyze(reference,stop)
    except (OSError,e.Failure):
        log.append('Эталон недоступен.')
        return None
    if not ref.usable or ref.fmt!='MOV':
        log.append('Нужен читаемый эталон MP4 или MOV с изображением и исправным индексом.')
        return None
    if not compatible_reference(path,ref,evidence,work,stop,log):
        return None
    e.space(work,2*path.stat().st_size+reference.stat().st_size)
    copy_local(reference,work/'reference.mp4',stop,lambda f:notify('Рабочая копия эталона',.82+.01*f))
    copy_local(path,work/'input.mp4',stop,lambda f:notify('Рабочая копия записи',.83+.02*f))
    options=[[],['-s','-sm']] if deep else [[]]
    best=None
    for i,extra in enumerate(options):
        out=work/f'rebuilt{i}.mp4'
        notify('Untrunc · восстановление moov',.86+.02*i)
        code=stream([str(UNTRUNC),'-n',*extra,'-dst',out.name,'reference.mp4','input.mp4'],
                    stop,cwd=work,timeout=600,folder=work)
        log.append('Untrunc · индекс по эталону'+(' с поиском блоков' if i else '')+
                   (' собран.' if not code and out.exists() else ' не подтверждён.'))
        if not out.is_file() or not out.stat().st_size:
            continue
        try:
            test=analyze(out,stop)
        except (OSError,e.Failure):
            continue
        if test.picture and (best is None or (test.usable,test.frames)>(best.usable,best.frames)):
            best=test
        if test.usable:
            break
    return best


def alignment(a):
    flags=[]
    v=a.video
    if not v.length:
        return flags
    for n,idx in enumerate(a.audio_ids):
        t=a.tracks[idx]
        shift=t.first-v.first
        if t.length and .25<abs(shift)<30 and abs(t.length-v.length)<.12:
            expr=f'({shift:.7f})/TB'
            flags+=['-bsf:a:'+str(n),f'setts=pts=PTS-{expr}:dts=DTS-{expr}']
    return flags


def stages(a,mode,sync):
    # Return (title, input options, output options, lossy, video-only).
    offset=alignment(a) if sync else []
    suffix=' и выравнивание начала дорожек' if offset else ''
    normal=['-c','copy',*offset]
    gen=['-fflags','+genpts+ignidx']
    skip=['-fflags','+genpts+ignidx+discardcorrupt','-err_detect','ignore_err']
    yield 'Пересборка MP4 и индекса'+suffix,[],normal,False,False
    yield 'Генерация PTS и обход старого индекса'+suffix,gen,[*normal,'-avoid_negative_ts','make_zero'],False,False
    if not mode:
        return
    if a.errors or a.truncated:
        yield 'Извлечение неповреждённых пакетов',skip,normal,False,False
    audio=['-c:a','aac','-b:a','192k','-af','aresample=async=1000']
    if a.media and a.media.audio and (not a.media.compatible or a.sync or not a.samples):
        yield 'Копирование видео и коррекция аудио AAC',gen,['-c:v','copy',*audio,*offset],True,False
    vid=['-c:v','libx264','-preset','veryfast','-crf','17','-threads:v',CPU,
         '-pix_fmt','yuv420p','-fps_mode','passthrough']
    pad='pad=ceil(iw/2)*2:ceil(ih/2)*2'
    fps=a.media.fps if a.media and 1<=a.media.fps<=240 else 0
    timed=pad+(f',setpts=N/({fps:.8f}*TB)' if a.timebad and fps else '')
    filters=['-vf',timed]
    if a.media and a.media.audio and a.media.compatible and a.samples and not a.sync:
        yield 'Восстановление H.264 с оригинальным звуком',gen,[*vid,*filters,'-c:a','copy'],True,False
    yield 'Программное H.264 · yuv420p и синхронизация AAC',skip,[*vid,*filters,*audio,*offset],True,False
    if mode!=2:
        return
    if a.media and a.media.audio:
        yield 'Пропуск необратимо повреждённых кадров',[
            '-fflags','+genpts+discardcorrupt','-err_detect','explode'],[*vid,*filters,*audio,*offset],True,False
    fmt={'MPEG':'mpeg','MPEGTS':'mpegts','AVI':'avi','MATROSKA':'matroska','MOV':'mov'}.get(a.fmt.upper())
    if fmt:
        extra=['-use_odml','0'] if fmt=='avi' else ['-ignore_editlist','1'] if fmt=='mov' else []
        forced=[*skip,'-probesize','50000000','-analyzeduration','30000000',*extra,'-f',fmt]
        yield 'Повторный поиск потоков · '+fmt,forced,[*vid,*filters,*audio,*offset],True,False
    if fmt=='mpeg':
        # The MPEG elementary decoder may still see pictures after loss of pack headers.
        yield 'Извлечение элементарного MPEG-видео',[*skip,'-f','mpegvideo'],[*vid,'-vf',pad],True,True
    if a.audio_ids or not a.media:
        yield 'Извлечение изображения без неисправного звука',skip,[*vid,*filters],True,True


def attempt(a,target,stage,stop,notify):
    name,pre,post,lossy,only=stage
    maps=['-map','0:V:0'] if only else ['-map','0:V','-map','0:a?']
    if a.media and a.video_count>1 and not only:
        maps=['-map',f'0:{a.media.index}','-map','0:a?'] if lossy else maps
    clean=['-map_metadata','-1','-map_metadata:s','-1'] if a.bad_tags else []
    cmd=[*FF,*SW,*pre,*e.INPUT,*maps,'-map_chapters','-1',*clean,*post,
         '-movflags','+faststart','-f','mp4',str(target)]
    def read(line):
        if line.startswith('out_time_us=') and a.media and a.media.duration>0:
            notify(max(0,min(1,e.number(line[12:])/1e6/a.media.duration)))
    with a.path.open('rb') as f:
        return stream(cmd,stop,f,target.parent,out=read,folder=target.parent)


def audio_rescue(a,work,stop):
    target=work/'sound.m4a'
    for codec in (['-c:a','copy'],['-c:a','aac','-b:a','192k']):
        target.unlink(missing_ok=True)
        with a.path.open('rb') as f:
            stream([*FF,'-fflags','+discardcorrupt+genpts','-err_detect','ignore_err',*e.INPUT,
                    '-map','0:a','-vn',*codec,'-f','mp4',str(target)],stop,f,work,folder=work)
        if not target.is_file() or not target.stat().st_size:
            continue
        with target.open('rb') as f:
            rc,_,log=e.call([e.FF,'-v','info','-nostdin','-xerror',*e.INPUT,'-map','0:a','-af',
                             'volumedetect',*NULL],stop,600,f)
        if not rc and any(float(x)>-90 for x in re.findall(r'max_volume: (-?[\d.]+)',log)):
            return target
    return None


def compatible_reference(path,ref,evidence,work,stop,log):
    """Only explicit user choices. Trial decode data from the broken file with the supplied parameter sets."""
    codec=evidence.codec
    if codec and ref.media.video!=codec:
        log.append('Эталон отклонён. Видеокодеки не совпадают.')
        return False
    if codec not in salvage.TYPES:
        log.append('Невозможно сопоставить кодек образца с исходной записью.')
        return False
    test=salvage.inspect(ref.path,stop)
    if not all(i in test.params[codec] for i in salvage.TYPES[codec]):
        log.append('В образце не найдены параметры видеодекодера.')
        return False
    if any(v!=test.params[codec].get(i) for i,v in evidence.params[codec].items()):
        log.append('Параметры образца отличаются от отдельных найденных заголовков. Выполняется проба на исходных кадрах.')
    test.spans=evidence.spans
    test.index=evidence.index
    trial=salvage.extract_nals(path,work,stop,test,codec,probe_only=True)
    if not trial:
        log.append('Проба на кадрах оригинала невозможна. Эталон не применён.')
        return False
    try:
        m=e.probe(trial,stop)
        if (m.width,m.height)!=(ref.media.width,ref.media.height):
            log.append('Разрешение кадров не соответствует эталону.')
            return False
        with trial.open('rb') as f:
            rc,out,err=e.call([e.FF,'-v','error','-xerror','-nostdin','-threads',CPU,
                               '-err_detect','explode','-f',codec,*e.INPUT,'-progress','pipe:1',
                               '-frames:v','12',*NULL],stop,40,f)
        if not rc and not err.strip() and re.search(rb'frame=[1-9]',out):
            log.append('Параметры образца проверены на видеоданных повреждённого файла.')
            return True
    except e.Failure:
        pass
    log.append('Эталон отклонён. Тестовые кадры оригинала не декодируются с его параметрами.')
    return False


def checked_variant(target,stop,log,progress=noop):
    if not target.is_file() or target.stat().st_size<128:
        return None
    try:
        test=analyze(target,stop,progress)
    except e.Failure:
        return None
    if not test.usable:
        log.append('Копия не прошла контроль. '+' '.join(test.issues[:4]))
        return None
    # Extra strict pass for hidden decoder errors, independent of successful muxing.
    with target.open('rb') as f:
        rc=stream([*FF,'-xerror','-err_detect','explode',*SW,*e.INPUT,'-map','0:V',
                   '-map','0:a?','-fps_mode','passthrough',*NULL],stop,f)
    if rc:
        log.append('Строгая проверка всех потоков обнаружила ошибку.')
        return None
    return test


def unwrapped(track,kind,work,stop,mode,log,audio=None):
    """Try lossless remux first. No synthetic image, sound, padding of duration or frame duplication."""
    try:
        raw=e.probe(track,stop)
    except e.Failure:
        log.append('Заголовки извлечённого потока не подтверждены.')
        return None
    if raw.video!=kind:
        return None
    rate=raw.fps if 1<=raw.fps<=240 else 25
    log.append(f'Извлечён {raw.video.upper()} {raw.width}×{raw.height}. Рабочая частота {rate:.3f} кадр/с. Исходные метки времени не подтверждены.')
    log.append('Без таблицы пакетов исходную синхронизацию подтвердить нельзя.')
    count=0
    def read(line):
        nonlocal count
        if line.startswith('frame='):
            count=max(count,int(e.number(line[6:])))
    with track.open('rb') as f:
        stream([*FF,*SW,'-f',kind,*e.INPUT,'-map','0:v:0','-fps_mode','passthrough',*NULL],stop,f,out=read)
    if not count:
        return None
    best=None
    for use_sound in ([True,False] if audio else [False]):
        for encode in ([False,True] if mode else [False]):
            name='H.264 с новой шкалой времени' if encode else 'упаковка исходных кадров в MP4'
            target=work/(track.stem+kind+f'-{int(use_sound)}-{int(encode)}.mp4')
            extra=[]
            if use_sound:
                acodec,apath=audio
                extra=['-protocol_whitelist','file','-f',acodec,'-i',apath.name,
                       '-map','0:v:0','-map','1:a:0','-c:a','copy']
            post=(['-c:v','libx264','-preset','veryfast','-crf','17','-threads:v',CPU,
                   '-pix_fmt','yuv420p','-vf',f'pad=ceil(iw/2)*2:ceil(ih/2)*2,setpts=N/({rate:.9f}*TB)',
                   '-fps_mode','passthrough'] if encode else ['-c:v','copy'])
            with track.open('rb') as f:
                stream([*FF,*SW,'-fflags','+genpts+discardcorrupt','-f',kind,'-r',f'{rate:.9f}',*e.INPUT,
                        *extra,*post,'-movflags','+faststart',str(target)],stop,f,work,folder=work)
            test=checked_variant(target,stop,log)
            if not test or test.frames>count or (use_sound and not test.audible):
                target.unlink(missing_ok=True)
                continue
            if best is None or test.frames>best[0].frames:
                best=(test,name)
            if test.frames==count:
                return best
        if best:
            break
    return best


def salvage_payload(path,work,stop,evidence,mode,notify,log):
    """Try in-band parameters, surviving decoder records, Annex B, JPEG and framed audio."""
    notify('Поиск кадров и самостоятельных аудиопакетов',.55)
    tracks=salvage.extra_tracks(path,work,stop,evidence)
    audio=next(((k,p) for k,p in tracks.items() if k in ('aac','mp3')),None)
    if audio:
        log.append('Найден аудиопоток '+audio[0].upper()+' с собственными заголовками.')
    salvage.identify(path,evidence,stop)
    for codec in ([evidence.codec] if evidence.codec in salvage.TYPES else []):
        for annex in (False,True):
            notify('Поиск '+codec.upper()+(' · Annex B' if annex else ' · блоки NAL'),.60+.04*annex)
            payload=salvage.extract_nals(path,work,stop,evidence,codec,annex)
            if payload:
                log.append('Найдены параметры декодера и возможные ключевые срезы '+codec.upper()+'.')
                candidate=unwrapped(payload,codec,work,stop,mode,log,audio)
                if candidate:
                    return candidate,audio
    if 'mjpeg' in tracks:
        notify('Проверка последовательности Motion JPEG',.71)
        candidate=unwrapped(tracks['mjpeg'],'mjpeg',work,stop,mode,log,audio)
        if candidate:
            return candidate,audio
    return None,audio


def patch_structure(a,work,stop,evidence,notify,log):
    if not evidence.changes:
        return None
    fixed=work/'structure.mp4'
    copy_local(a.path,fixed,stop,lambda f:notify('Пересборка заголовков на рабочей копии',.26+.04*f))
    with fixed.open('r+b') as out:
        for pos,raw in evidence.changes.items():
            out.seek(pos)
            out.write(raw)
    log.append('Восстановлены границы или имена блоков по сохранившимся вложенным таблицам.')
    try:
        test=analyze(fixed,stop)
        if test.picture:
            return test
    except e.Failure:
        pass
    return None




def try_stages(src,mode,sync,compat,stop,work,notify,log,base,end):
    steps=list(stages(src,mode,sync))
    best=None
    plan=adaptive.Planner(src,steps)
    for i in range(len(steps)):
        stage=plan.take()
        e.check(stop)
        label,_,post,lossy,only=stage
        start=base+(end-base)*i/len(steps)
        width=(end-base)/len(steps)
        notify(label,start)
        target=work/f'{round(base*100)}-try{i}.mp4'
        e.space(work)
        code=attempt(src,target,stage,stop,lambda p:notify(label,start+.54*width*p))
        log.append(f'{i+1}. {label}.')
        detail=adaptive.current().last[1] if adaptive.current() else ''
        if not target.is_file() or target.stat().st_size<128:
            log.append('Нет читаемого результата.')
            plan.feedback(stage,'Нет читаемого результата. Уточняем выбор по ошибке обработчика.',code,detail)
            target.unlink(missing_ok=True)
            continue
        candidate=checked_variant(target,stop,log,lambda s,p:notify('Контроль · '+s,start+width*(.54+.46*p)))
        if not candidate or (src.audible and candidate.samples and not candidate.audible):
            plan.feedback(stage,'Контроль потоков не пройден. '+log[-1][:240],code,detail+' '+log[-1])
            target.unlink(missing_ok=True)
            continue
        missing_audio=len(candidate.audio_ids)<len(src.audio_ids) or (src.audible and not candidate.audible)
        shorter=candidate.frames<src.frames or candidate.video.length+.3<src.video.length
        lost_track=candidate.video_count<src.video_count
        if code:
            log.append('Обработка прервалась, проверена читаемая часть.')
        needs_compat=mode>0 and (candidate.pix not in ('yuv420p','yuvj420p') or
                                 (compat and candidate.media.video!='h264'))
        score=(not missing_audio and not lost_track,not shorter,not candidate.sync,not needs_compat,
               candidate.frames,not lossy,not code)
        plan.feedback(stage,f'Кадров {candidate.frames}, потери звука {missing_audio}, короче {shorter}, сдвиг {candidate.sync}, нужна совместимость {needs_compat}.',code,detail)
        if missing_audio:plan.audio=True
        if best is None or score>best[0]:
            if best:
                best[1].path.unlink(missing_ok=True)
            best=(score,candidate,label,code,missing_audio or shorter or lost_track or needs_compat,lossy)
        else:
            target.unlink(missing_ok=True)
        if not any((shorter,missing_audio,lost_track,needs_compat,code,candidate.sync and sync)):
            break
        if candidate.sync and not alignment(src) and not src.timebad and not any((shorter,missing_audio,lost_track,needs_compat,code)):
            log.append('Автоматическое смещение без надёжной опоры не применено.')
            break
    return best


def process(path,mode,folder,reference,stop,notify=noop,gpu=False,sync=True,compat=False,extras=False):
    return adaptive.execute(_process,path,mode,folder,reference,stop,notify,gpu,sync,compat,extras)

def _process(path,mode,folder,reference,stop,notify,gpu,sync,compat,extras):
    import deep
    if mode==SMART:
        import smart
        return smart.process(Path(path),folder,reference,stop,notify,gpu,sync,compat,extras)
    selected=deep.refs(reference)
    if mode in (2,MAXIMUM) or (mode>=0 and (extras or len(selected)>1)):
        try:
            return deep.recover(path,mode,folder,selected,stop,notify,gpu,sync,compat,extras)
        except (OSError,e.Failure) as exc:
            return Result(FAIL,str(exc))
    return legacy(path,mode,folder,selected[0] if selected else None,stop,notify,gpu,sync,compat)


def legacy(path,mode,folder,reference,stop,notify=noop,gpu=False,sync=True,compat=False):
    """mode -1 analyzes only. Other values correspond to MODES."""
    path=Path(path)
    try:
        initial=fileinfo(path)
    except (OSError,e.Failure) as exc:
        return Result(FAIL if mode>=0 else 'Ошибка проверки',str(exc))
    a=analyze(path,stop,lambda label,p:notify(label,p*(1 if mode<0 else .22)),gpu)
    log=['ДИАГНОСТИКА',a.summary()]
    def finish(status,out=None):
        e.check(stop)
        return Result(status,'\n'.join([*log,'',status]+([str(out)] if out else [])),out)
    if mode<0:
        if not a.media and (a.needref or not a.audio_ids):
            ev=salvage.inspect(path,stop)
            salvage.identify(path,ev,stop)
            log.extend(ev.describe())
            if ev.index:log.extend(ev.index.describe())
        return finish('Есть замечания' if a.issues else 'Проверено')
    log.extend(['','ВОССТАНОВЛЕНИЕ · '+MODES[mode]])
    if mode==AUTO:
        mode=2
    if mode and compat:
        log.append('Запрошена совместимость с проигрывателями H.264.')
    if a.frames and not a.picture and not a.errors and not a.incomplete and not (a.audible and mode==2):
        log.append('Во всех кадрах нет различимого изображения. Файл результата не создавался.')
        return finish(FAIL)
    dest=e.local(folder or path.parent)
    if not dest.is_dir():
        raise e.Failure('Папка сохранения недоступна.')
    e.space(dest,initial[0] if not mode else min(initial[0],64*1024**2))
    with tempfile.TemporaryDirectory(prefix='.uvcr-work-',dir=dest) as directory:
        work=Path(directory)
        src=a
        evidence=None
        best=None
        audio=None
        def sound_only(track):
            if fileinfo(path)!=initial:
                raise e.Failure('Файл изменился во время работы.')
            log.append('Изображение не восстановлено. Сохранён только проверенный звук M4A.')
            e.check(stop)
            return finish(PART,e.publish(track,dest,path.stem+'_repaired'))
        log.append('Сначала используются только данные исходной записи.')
        if a.needref or (not a.media and not a.audio_ids) or (a.fmt=='MOV' and (not a.picture or a.truncated or a.errors or a.timebad)):
            notify('Поиск уцелевших таблиц и конфигурации кодека',.23)
            evidence=salvage.inspect(path,stop)
            if evidence.changes:
                repaired=patch_structure(a,work,stop,evidence,notify,log)
                if repaired and repaired.frames>=a.frames:
                    src=repaired
        # A normal demux attempt also handles a misleading suffix. No MP4 reader can
        # demux a bare mdat; in that case go straight to the elementary streams.
        if src.media or (not src.audio_ids and not (evidence and evidence.is_mp4 and a.needref)):
            log.append('Проверка контейнера FFmpeg и восстановление временной шкалы.')
            best=try_stages(src,mode,sync,compat,stop,work,notify,log,.31 if src is not a else .24,
                            .54 if not src.picture else .96)
        if not best and (not src.media or not src.picture or a.needref or a.truncated or (mode==2 and src.fmt=='MOV')):
            if evidence is None:
                evidence=salvage.inspect(path,stop)
            log.append('Независимый поиск видеокадров и звука в содержимом файла.')
            extracted,audio=salvage_payload(path,work,stop,evidence,mode,notify,log)
            log.extend(evidence.describe())
            if extracted:
                result,method=extracted
                best=(None,result,method,0,True,False)
                if not result.audio_ids:
                    log.append('Доступно только видео. Восстановить аудиопоток по сохранившимся заголовкам не удалось.')
        saved_sound=None
        if not best and (mode==2 or audio or a.needref):
            notify('Поиск уцелевшего звука',.77)
            if audio:
                saved_sound=audio_rescue(Audit(audio[1]),work,stop)
            if not saved_sound and (a.audio_ids or not a.media):
                saved_sound=audio_rescue(a,work,stop)
        ask=bool(not best and evidence and evidence.reference_possible and not src.picture)
        if ask and reference:
            log.append('Самостоятельное восстановление изображения не удалось. Проверка указанного образца.')
            try:
                rebuilt=recover_atoms(path,Path(reference),work,mode==2,stop,notify,log,evidence)
            except (OSError,e.Failure) as exc:
                log.append('Эталон не применён. '+str(exc).splitlines()[0])
                rebuilt=None
            if rebuilt:
                src=rebuilt
                log.extend(['Проверка после Untrunc',src.summary()])
                best=try_stages(src,mode,sync,compat,stop,work,notify,log,.89,.99)
        if not best:
            if saved_sound:
                return sound_only(saved_sound)
            if ask:
                log.append('Найдены границы кодированных срезов, но доступных параметров недостаточно для проверенного видео. '
                           'Для попытки через Untrunc можно добавить исправный файл с той же камеры и с теми же настройками.')
                return finish(REF)
            log.append('Не найдено пригодных для публикации потоков. Пустой или повреждённый результат не сохранён.'+
                       (' Попробуйте режим «Авто».' if mode<2 else ''))
            return finish(FAIL)

        _,result,method,code,loss,lossy=best
        log.extend(['','КОНТРОЛЬ РЕЗУЛЬТАТА','Выбран метод «'+method+'».',result.summary()])
        log.append(f'Доступно видеокадров в сохранённом результате — {result.frames}.')
        if a.expected and a.fmt=='MOV' and a.expected==a.video.count and a.expected>=result.frames and not a.timebad:
            log.append(f'Пропущено по сравнению с таблицей оригинала — {a.expected-result.frames} кадров.')
        else:
            log.append('Точное число утраченных кадров установить нельзя.')
        partial=bool(loss or code or a.truncated or a.errors or a.incomplete or not a.picture or result.sync or result.suspicious or result.freezes
                     or src is not a or (a.frames and a.frames>result.frames)
                     or (a.expected>result.frames and a.fmt=='MOV' and not a.timebad)
                     or (a.samples and not result.audible))
        if partial:
            log.append('Полнота или исходная синхронизация не подтверждена. Проверьте запись вручную.')
        if fileinfo(path)!=initial:
            raise e.Failure('Файл изменился во время работы. Повторите анализ.')
        e.check(stop)
        output=e.publish(result.path,dest,path.stem+'_repaired')
        job=adaptive.current()
        if job and a.media and not code and not result.suspicious and not result.sync and not loss and not result.freezes:
            for stage in stages(src,mode,sync):
                if stage[0]==method:
                    job.remember(output,a.fmt,a.media.video,adaptive.Planner(a,[]).features,adaptive.stage_id(stage),
                        dict(input=stage[1],output=stage[2]),[method,'полное декодирование и перемотка'],
                        'Контейнер и пакеты',a.issues[:6],a.media.audio)
                    break
        return finish(PART if partial else OK,output)
