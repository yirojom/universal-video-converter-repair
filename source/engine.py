"""Local-only FFmpeg backend for Universal Video Converter (Windows)."""
import ctypes
import json
import math
import os
import shutil
import stat
import subprocess as sp
import sys
import tempfile
import threading
import time
from collections import deque
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path

ROOT = Path(sys.executable if getattr(sys, 'frozen', False) else __file__).resolve().parent
BIN = ROOT / 'bin' if (ROOT / 'bin').is_dir() else ROOT.parent / 'bin'
FF, PROBE = [str(BIN / (name + '.exe')) for name in ('ffmpeg', 'ffprobe')]
INPUT = ['-max_alloc','268435456','-protocol_whitelist', 'fd', '-i', 'fd:']
ENGINES = {'nvenc': 'NVIDIA NVENC', 'qsv': 'Intel Quick Sync', 'amf': 'AMD AMF', 'cpu': 'Процессор'}
QUALITY = ['Без перекодирования', 'Максимальное', 'Высокое', 'Среднее', 'Минимальный размер']
RES = {'Исходное': None, '2160p · 4K': (3840,2160), '1440p · 2K': (2560,1440),
       '1080p · Full HD': (1920,1080), '720p · HD': (1280,720), '480p': (854,480), '360p': (640,360)}
FPS = {'Исходная': None, '23,976': '24000/1001', '24': '24', '25': '25',
       '29,97': '30000/1001', '30': '30', '50': '50', '59,94': '60000/1001', '60': '60', '120': '120'}
RESERVE = 32 * 1024**2
ENV = {k:v for k,v in os.environ.items() if k.upper() not in ('FFREPORT','AV_LOG_FORCE_COLOR')}
ENV['AV_LOG_FORCE_NOCOLOR'] = '1'


class Failure(Exception):
    pass


class Cancelled(Exception):
    pass


def check(stop):
    if stop.is_set():
        raise Cancelled()


def local(path):
    """Reject UNC, mapped shares, alternate streams, links and placeholders before opening."""
    p = Path(path)
    if (len(p.drive) != 2 or not p.is_absolute() or '..' in p.parts or
            ':' in str(p)[2:] or ctypes.windll.kernel32.GetDriveTypeW(p.anchor) not in (2,3,5,6)):
        raise Failure('Выберите файл или папку на локальном диске.')
    cur = Path(p.anchor)
    for part in p.parts[1:]:
        cur /= part
        attr = os.lstat(cur).st_file_attributes
        if attr & (stat.FILE_ATTRIBUTE_REPARSE_POINT | stat.FILE_ATTRIBUTE_OFFLINE | 0x400000 | 0x40000):
            raise Failure('Скопируйте файл в обычную локальную папку без ссылок и облачных файлов.')
    return p


def memory_limit(proc):
    # Per-worker Windows process commit limit. Nested jobs can be disabled
    # by the host. Decoder allocation limits remain active independently.
    try:
        from ctypes import wintypes as w
        k=ctypes.WinDLL('kernel32',use_last_error=True)
        create=k.CreateJobObjectW
        create.restype=w.HANDLE
        handle=create(None,None)
        if not handle:return
        try:
            # JOBOBJECT_EXTENDED_LIMIT_INFORMATION, Win64 ABI.
            if ctypes.sizeof(ctypes.c_void_p)!=8:return
            job=ctypes.create_string_buffer(144)
            ctypes.c_uint32.from_buffer(job,16).value=0x100
            ctypes.c_uint64.from_buffer(job,112).value=3*1024**3
            if k.SetInformationJobObject(w.HANDLE(handle),9,job,144):
                k.AssignProcessToJobObject(w.HANDLE(handle),w.HANDLE(int(proc._handle)))
        finally:k.CloseHandle(w.HANDLE(handle))
    except (AttributeError,OSError,ValueError):pass

def spawn(cmd, src=None):
    proc=sp.Popen(cmd, stdin=src if src else sp.DEVNULL, stdout=sp.PIPE, stderr=sp.PIPE,
                    shell=False, creationflags=sp.CREATE_NO_WINDOW, env=ENV)
    memory_limit(proc)
    return proc


def kill(proc):
    if proc.poll() is None:
        proc.kill()
    proc.wait()


def call(cmd, stop, seconds, src=None):
    check(stop)
    deadline = time.monotonic() + seconds
    with spawn(cmd, src) as proc:
        try:
            while True:
                check(stop)
                try:
                    out, err = proc.communicate(timeout=.15)
                    import adaptive
                    diagnostic=err.decode('utf-8','replace')[-1400:]
                    adaptive.record(cmd,proc.returncode,diagnostic)
                    return proc.returncode, out, diagnostic
                except sp.TimeoutExpired:
                    if time.monotonic() > deadline:
                        import adaptive
                        adaptive.record(cmd,'timeout','Нет ответа до истечения лимита.')
                        raise Failure('Превышено время ожидания ответа FFmpeg.')
        finally:
            kill(proc)


def number(n):
    try:
        x = float(Fraction(str(n)))
        return x if math.isfinite(x) else 0
    except (ValueError, ZeroDivisionError, OverflowError):
        return 0


@dataclass(frozen=True)
class Media:
    path: Path
    size: int
    duration: float
    video: str
    audio: tuple
    width: int
    height: int
    fps: float
    index: int
    sar: float
    rotated: bool
    mtime: int

    @property
    def compatible(self):
        return (self.video in {'h264','hevc','av1','vp9','mpeg4','mpeg2video','mpeg1video','h263','vvc'}
                and all(a in {'aac','mp3','ac3','eac3','alac','opus','flac','mp2','dts'} for a in self.audio))


def probe(path, stop):
    p = local(path)
    info = p.stat()
    if not stat.S_ISREG(info.st_mode) or not info.st_size:
        raise Failure('Файл пуст или недоступен.')
    cols = ('format=duration:stream=index,codec_type,codec_name,width,height,avg_frame_rate,'
            'r_frame_rate,duration,sample_aspect_ratio:stream_disposition=attached_pic,default:stream_side_data=rotation')
    with p.open('rb') as src:
        status, out, err = call([PROBE,'-v','error','-show_entries',cols,'-of','json',*INPUT],stop,40,src)
    if status:
        raise Failure('Не удалось прочитать видео. Проверьте формат и целостность файла.\n' + err)
    data = json.loads(out)
    streams = data.get('streams',[])
    video = [v for v in streams if v.get('codec_type') == 'video'
             and not v.get('disposition',{}).get('attached_pic') and v.get('width') and v.get('height')]
    if not video:
        raise Failure('В файле нет доступной видеодорожки.')
    v = max(video,key=lambda i:i.get('disposition',{}).get('default',0))
    audio = tuple(s.get('codec_name','?') for s in streams if s.get('codec_type')=='audio')
    duration = number(data.get('format',{}).get('duration')) or number(v.get('duration'))
    rot = any(abs(i.get('rotation',0)) % 180 == 90 for i in v.get('side_data_list',[]))
    return Media(p,info.st_size,duration,v.get('codec_name','?'),audio,v['width'],v['height'],
                 number(v.get('avg_frame_rate')) or number(v.get('r_frame_rate')),v['index'],
                 number(v.get('sample_aspect_ratio','1:1').replace(':','/')) or 1,rot,info.st_mtime_ns)


@dataclass(frozen=True)
class Options:
    codec: str = 'h264'
    quality: int = 2
    resolution: tuple | None = None
    fps: str | None = None
    device: str = 'auto'


def encoder(opts, device):
    codec = opts.codec
    q = [0,15,19,24,30][opts.quality] + (1 if codec == 'hevc' else 0)
    if device == 'cpu':
        return ['-c:v','libx264' if codec == 'h264' else 'libx265','-preset','medium','-crf',str(q)]
    result = ['-c:v',codec+'_'+device]
    if device == 'nvenc':
        return result + ['-preset','p5','-rc','vbr','-cq',str(q),'-b:v','0']
    if device == 'amf':
        return result + ['-quality','quality','-rc','cqp','-qp_i',str(q),'-qp_p',str(q+2)]
    return result + ['-global_quality',str(q),'-preset','medium']


def hardware(stop):
    available = {'h264': [], 'hevc': []}
    for dev in ('nvenc','qsv','amf'):
        for codec in available:
            cmd = [FF,'-nostdin','-v','error','-f','lavfi','-i','color=s=640x360:r=25',
                   '-frames:v','3',*encoder(Options(codec),dev),'-f','null','-']
            try:
                if call(cmd,stop,12)[0] == 0:
                    available[codec].append(dev)
            except Failure:
                pass
    return available


def filters(m,opts):
    chain = []
    if opts.resolution:
        w,h = opts.resolution
        ratio = m.width*m.sar/m.height
        if m.rotated:
            ratio = 1/ratio
        if ratio < 1:
            w,h = h,w
        # Fit inside the chosen box, including anamorphic and portrait video.
        w,h = min(w,h*ratio),min(h,w/ratio)
        chain.extend([f'scale={max(2,round(w/2)*2)}:{max(2,round(h/2)*2)}:flags=lanczos','setsar=1'])
    elif m.width % 2 or m.height % 2:
        chain.append('pad=ceil(iw/2)*2:ceil(ih/2)*2')
    if opts.fps:
        chain.append('fps='+opts.fps)
    return ['-vf',','.join(chain)] if chain else []


def command(m,opts,device,tmp):
    cmd = [FF,'-hide_banner','-nostdin','-n','-loglevel','error','-xerror','-progress','pipe:1',
           '-nostats','-stats_period','0.25',*INPUT,'-map',f'0:{m.index}','-map','0:a?','-map_chapters','-1']
    if not opts.quality:
        cmd += ['-c','copy']
    else:
        cmd += [*filters(m,opts),'-pix_fmt','yuv420p','-fps_mode','passthrough',
                '-enc_time_base:v','filter' if opts.fps else 'demux',
                *encoder(opts,device),'-c:a','aac','-b:a','192k']
    if (opts.codec if opts.quality else m.video) == 'hevc':
        cmd += ['-tag:v','hvc1']
    return [*cmd,'-movflags','+faststart','-f','mp4',str(tmp)]


def space(folder, needed=0):
    free = shutil.disk_usage(folder).free
    if free < needed + RESERVE:
        raise Failure(f'Мало места на диске. Свободно {free/2**20:.0f} МБ, нужно не менее {(needed+RESERVE)/2**20:.0f} МБ.')


def encode(cmd, m, folder, stop, report):
    errors = deque(maxlen=8)
    stats = {}
    def lines(stream, is_error):
        for raw in stream:
            line = raw.decode('utf8','replace').strip()
            if is_error:
                errors.append(line[-500:])
            else:
                key,_,value = line.partition('=')
                stats[key] = value
    with m.path.open('rb') as src, spawn(cmd,src) as proc:
        readers = [threading.Thread(target=lines,args=(s,e),daemon=True)
                   for s,e in ((proc.stdout,False),(proc.stderr,True))]
        for t in readers:
            t.start()
        try:
            last_disk = 0
            while proc.poll() is None:
                check(stop)
                if time.monotonic()-last_disk >= 1:
                    space(folder)
                    last_disk = time.monotonic()
                sec = number(stats.get('out_time_us'))/1e6
                speed = number(stats.get('speed','').strip().rstrip('x'))
                pct = max(0,min(99,sec*100/m.duration)) if m.duration>0 else None
                eta = max(0,(m.duration-sec)/speed) if speed>0 and m.duration>0 else None
                report(pct,speed,eta)
                stop.wait(.12)
        finally:
            kill(proc)
            for t in readers:
                t.join()
        check(stop)
        if proc.returncode:
            raise Failure('FFmpeg не смог обработать файл.\n' + '\n'.join(errors))


def publish(tmp, folder, stem):
    # Windows rename fails atomically if the target already exists.
    for i in range(1,100001):
        target = folder / (stem + (f' ({i})' if i>1 else '') + tmp.suffix)
        try:
            tmp.rename(target)
            return target
        except FileExistsError:
            continue
    raise Failure('Нет свободного имени для результата.')


def convert(m, opts, folder, available, stop, state, report):
    check(stop)
    info = local(m.path).stat()
    if (info.st_size,info.st_mtime_ns) != (m.size,m.mtime):
        raise Failure('Файл изменился. Удалите его из очереди и добавьте заново.')
    dest = local(folder or m.path.parent)
    if not dest.is_dir():
        raise Failure('Папка сохранения недоступна.')
    space(dest, m.size if not opts.quality else min(m.size, 64*1024**2))
    gpu = available.get(opts.codec,[])
    if not opts.quality:
        devices = ['copy']
    elif opts.device == 'auto':
        devices = gpu[:1] + ['cpu']
    else:
        devices = ([opts.device] if opts.device in gpu else []) + ['cpu']
    with tempfile.TemporaryDirectory(prefix='.uvc-',dir=dest) as d:
        for i,dev in enumerate(devices):
            check(stop)
            label = 'Без перекодирования' if dev=='copy' else ENGINES[dev]
            if i or (dev=='cpu' and opts.device not in ('auto','cpu')):
                label += ' · резерв'
            state(label)
            tmp = Path(d)/'video.mp4'
            try:
                encode(command(m,opts,dev,tmp),m,dest,stop,report)
            except Failure as exc:
                if dev == 'copy':
                    raise Failure('Не удалось перенести потоки. Выберите качество «Высокое».\n'+str(exc)) from exc
                if dev=='cpu':
                    raise
                tmp.unlink(missing_ok=True)
                space(dest)
                continue
            check(stop)
            state('Проверка MP4')
            result = probe(tmp,stop)
            expected = opts.codec if opts.quality else m.video
            if (result.video != expected or len(result.audio)!=len(m.audio)
                or (not opts.quality and result.audio!=m.audio)
                or (m.duration>3 and 0<result.duration<m.duration*.90-1)):
                raise Failure('Проверка потоков или длительности MP4 не пройдена.')
            check(stop)
            return publish(tmp,dest,m.path.stem), label
