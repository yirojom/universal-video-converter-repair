"""Evidence-based AVC recovery. No template pictures are ever written to an output."""
from pathlib import Path
from mmap import mmap,ACCESS_READ
from dataclasses import dataclass
import re,threading,os,tempfile,shutil,time
import avc
import adaptive
import engine as e
import repair as r
import salvage
import rebuild as rb

MAXIMUM=4
LIMIT=72
def refs(value):
    if not value:return []
    return list(dict.fromkeys(Path(x) for x in (value if isinstance(value,(list,tuple)) else [value])))

def render_config(w,h,rate,opts,stop):
    args=[]
    for field in ('psy','ref','cabac','bframes','b_pyramid','8x8dct','weightp','weightb','constrained_intra','open_gop','keyint'):
        if field in opts and opts[field].isdigit():
            v=int(opts[field])
            if v<=10000 and (field not in ('ref','bframes') or v<=16):
                args.append(field.replace('_','-')+'='+str(v))
    cmd=[e.FF,'-v','error','-nostdin','-f','lavfi','-i',f'color=s={w}x{h}:r={rate}:d=0.1',
         '-frames:v','1','-threads','2','-c:v','libx264','-preset','medium']
    if args:cmd+=['-x264-params',':'.join(args)]
    code,data,err=e.call([*cmd,'-f','h264','pipe:1'],stop,12)
    if code:return None
    parts=re.split(rb'\x00\x00\x00?\x01',data)
    if len(parts)<3:return None
    try:
        avc.config(*parts[1:3])
        return tuple(parts[1:3])
    except avc.Bad:return None

def write_raw(d,frames,params,target,stop):
    with target.open('wb') as f:
        for i,(l,h,key) in enumerate(frames):
            if not i%64:
                e.check(stop)
                e.space(target.parent,h-l)
            if key and params:
                for unit in params:f.write(avc.START+unit)
            f.write(avc.START)
            f.write(d[l:h])

def probe_group(d,frames,params,work,stop):
    if not frames:return False,'Нет границ кадров.'
    try:
        cfg=avc.config(*params)
        avc.order(d,frames,cfg)
    except avc.Bad:
        return False,'Срезы и параметры SPS/PPS противоречат друг другу.'
    raw=work/'trial.h264'
    write_raw(d,frames,params,raw,stop)
    with raw.open('rb') as f:
        status,out,err=e.call([e.FF,'-v','error','-nostdin','-threads','2','-xerror','-err_detect','explode',
                               '-f','h264',*e.INPUT,'-fps_mode','passthrough','-progress','pipe:1','-f','null','-'],
                              stop,60,f)
    counts=re.findall(rb'frame=(\d+)',out)
    good=not status and not err.strip() and counts and int(counts[-1])==len(frames)
    return bool(good),'' if good else err[:360] if err else 'Не совпало число декодированных кадров.'

def segments(frames):
    cuts=[i for i,f in enumerate(frames) if f[2]]+[len(frames)]
    return [frames[x:y] for x,y in zip(cuts,cuts[1:])]

@dataclass
class Candidate:
    config:tuple
    label:str
    score:int
    count:int
    reference:Path|None=None

def change_qp(config,qp):
    # Rewrite just pic_init_qp_minus26 (signed Exp-Golomb), retaining rbsp_stop_one_bit.
    s,p=config
    start,end=avc.pps(p)['qp_range']
    bits=''.join(format(i,'08b') for i in avc.Bits(p[1:]).b)
    value=bin(1+2*abs(qp-26)-int(qp>26))[2:]
    body=bits[:start]+'0'*(len(value)-1)+value+bits[end:].rstrip('0')
    body+='0'*(-len(body)%8)
    raw=int(body,2).to_bytes(len(body)//8,'big')
    escaped=re.sub(rb'\x00\x00(?=[\x00-\x03])',lambda _:bytes([0,0,3]),raw)
    pair=(s,p[:1]+escaped)
    avc.check(avc.config(*pair)['qp']==qp)
    return pair

def low_delay(d,index,groups,rate,work,stop,notify,log):
    # No B slices; verify frame_num increments, IDR resets and reference flags
    # before trying POC type 2. First isolate entropy/QP with one real IDR.
    if index.params or len(index.frames)<12:return None
    sample=index.frames[:256]
    nums=[avc.field(d,a,b) for a,b,key in sample]
    if any(not d[a]&96 or kind%5 not in (0,2) for (a,b,_),(_,kind,num) in zip(sample,nums)):return None
    if sum(k or n[2]==(prev[2]+1)%16 for prev,n,(_,_,k) in zip(nums,nums[1:],sample[1:]))<.93*(len(nums)-1):return None
    part=max(groups[:6],key=len)[:12]
    attempts=0
    # CAVLC does not signal the grid via CABAC context failures. Read the
    # last plausible column of a wide IDR, then require a P-slice decode.
    cavlc={'cabac':'0','8x8dct':'0','weightp':'0','bframes':'0','ref':'1','psy':'0'}
    initial=render_config(4096,160,rate,cavlc,stop)
    if initial:
        for i in avc.spread(len(groups),3):
            block=groups[i][:12]
            ok,msg=probe_group(d,block[:1],change_qp(initial,26),work,stop)
            attempts+=1
            hit=re.search(r'decoding MB (\d+) 0',msg)
            if not hit or not 8<=int(hit[1])<=258:continue
            for width in (int(hit[1]),int(hit[1])-1,int(hit[1])-2):
                if width>256:continue
                pair=render_config(width*16,160,rate,cavlc,stop)
                attempts+=1
                if pair and probe_group(d,block,change_qp(pair,26),work,stop)[0]:
                    log.append(f'Ошибки строки макроблоков сузили поиск до ширины {width*16}. CAVLC, POC 2, QP 26 — проверяемая гипотеза.')
                    return width,cavlc,26,attempts
    for transform in ('0','1'):
        options={'bframes':'0','8x8dct':transform,'ref':'2'}
        initial=render_config(4096,160,rate,options,stop)
        if not initial:continue
        for qp in (26,23,20,19,22,18,24,21,25,27,28,30,17,16,15,29,31,32):
            notify('Проверка структуры опорных кадров',.29+attempts*.002)
            attempts+=1
            header=change_qp(initial,qp)
            ok,msg=probe_group(d,part[:1],header,work,stop)
            hit=re.search(r'decoding MB (\d+) 0',msg)
            if not hit or not 8<=int(hit[1])<=258:continue
            for width in (int(hit[1])-1,int(hit[1])-2,int(hit[1])):
                for ref in ('2','1','3','4'):
                    options['ref']=ref
                    pair=render_config(width*16,160,rate,options,stop)
                    if not pair:continue
                    attempts+=1
                    if attempts>48:return None
                    if probe_group(d,part,change_qp(pair,qp),work,stop)[0]:
                        log.append(f'Подтверждена проба без B-срезов. POC 2, опорных кадров {ref}, QP {qp}, 8×8 {transform}. Проб — {attempts}.')
                        return width,options,qp,attempts
    return None

def propose(d,index,groups,rate,work,stop,notify,log,maximum):
    """Probe only decoder metadata. Search bounded macroblock grids and verify the largest passing height."""
    if not groups or not maximum:return []
    if not index.params and max(map(len,groups))<4:
        log.append('Без SEI и нескольких срезов недостаточно оснований для подбора параметров.')
        return []
    opts=index.params
    if opts.get('interlaced','0')!='0' or opts.get('sliced_threads','0')!='0':
        log.append('Синтез параметров для чересстрочных и многосрезовых потоков отключён.')
        return []
    extra=low_delay(d,index,groups,rate,work,stop,notify,log)
    limit=LIMIT
    if extra:
        mb,opts,qp,used=extra
        limit-=used
    part=max(groups[:6],key=len)[:12]
    cache={}
    def try_grid(mb,rows):
        if (mb,rows) in cache:return cache[mb,rows]
        if len(cache)>=limit:return False,None,''
        e.check(stop)
        notify(f'Проверка SPS/PPS · {mb*16}×{rows*16}',.28+.18*len(cache)/LIMIT)
        guess=render_config(mb*16,rows*16,rate,opts,stop)
        if guess and extra:guess=change_qp(guess,qp)
        ok,msg=probe_group(d,part,guess,work,stop) if guess else (False,'')
        cache[mb,rows]=ok,guess,msg
        return ok,guess,msg
    widths=[120,80,40,60,45,68,34,48,54,24,20,64,32,90,100,160,240,30,22,44,50,16,10,36,128]
    if extra:widths=[mb]
    best=[]
    while widths and len(cache)<limit-10:
        width=widths.pop(0)
        valid,conf,msg=try_grid(width,10)
        if not valid:
            # At the first invalid macroblock of row 0 the true width is often nearby.
            bad=re.search(r'decoding MB (\d+) 0',msg)
            if bad:
                x=int(bad.group(1))
                for w in (x-2,x,x-1):
                    if 8<=w<=256 and (w,10) not in cache:
                        if w in widths:widths.remove(w)
                        widths.insert(0,w)
            continue
        low,high=10,257
        while high>low+1:
            mid=(low+high)//2
            if try_grid(width,mid)[0]:low=mid
            else:high=mid
        valid,conf,msg=try_grid(width,low)
        if not valid or low>=256 or (width,high) not in cache or cache[width,high][0]:continue
        samples=[g[:24] for g in (groups[i] for i in avc.spread(len(groups)))]
        good=sum(probe_group(d,s,conf,work,stop)[0] for s in samples)
        if good:
            item=Candidate(conf,'Экспериментальная сетка x264',round(300*good/len(samples))+10,good)
            item.settings=dict(width=width*16,height=low*16,qp=avc.config(*conf)['qp'],ref=3,cabac=1,bframes=3,**{'8x8dct':1})
            item.settings.update({k:int(v) for k,v in opts.items() if k in ('ref','cabac','bframes','8x8dct','psy','weightp','weightb','b_pyramid','keyint') and v.isdigit() and len(v)<6})
            best.append(item)
            if good==len(samples):break
    log.append(f'Испытано пар параметров SPS/PPS — {len(cache)} из {LIMIT}. Проверены границы макроблоков и фрагменты реальных GOP.')
    if best:
        log.append('Параметры получены экспериментально. Неизвестны точное кадрирование, исходное соотношение сторон пикселя и исходный уровень профиля.')
    return best

def description(conf):
    return (f"{conf['width']}×{conf['height']}, профиль {conf['profile']}, уровень {conf['level']/10:g}, "
            f"кадр/с {conf['rate']:.4g}, CABAC {conf['cabac']}, SPS {conf['sid']}, PPS {conf['pid']}, "
            f"frame_num {conf['frame_bits']} бит, POC {conf['poc_bits']} бит")

def from_references(d,index,groups,chosen,work,stop,notify,log,rate,known,anonymous=False):
    options=[]
    if not chosen:return options
    if len(chosen)>12:
        log.append('За один проход проверяются первые 12 образцов.')
    for j,path in enumerate(chosen[:12]):
        display=f'№{j+1}' if anonymous and path not in anonymous else path.name
        notify(f'Эталон {j+1} · {display}',.46+.08*j/min(12,len(chosen)))
        e.check(stop)
        try:
            r.fileinfo(path)
            if path.samefile(index.path):raise e.Failure('Совпадает с повреждённым файлом.')
            m=e.probe(path,stop)
            log.append(f'Образец {j+1} · {display} · {m.video}, {m.width}×{m.height}, {m.fps:.4g} кадр/с, звук {", ".join(m.audio) or "нет"}.')
            if m.video!='h264':
                log.append('Кодек не соответствует найденным срезам H.264.')
                continue
            ev=salvage.inspect(path,stop)
            if not ev.params['h264']:salvage.identify(path,ev,stop)
            params=ev.params['h264']
            if 7 not in params or 8 not in params:
                log.append('Образец не содержит проверяемых SPS/PPS.')
                continue
            cfg=params[7],params[8]
            meta=avc.config(*cfg)
            log.append(description(meta))
            bonus=0
            if known:
                diff=[k for k in ('width','height','profile','level','cabac','poc_bits','frame_bits','pid','sid') if meta[k]!=known[k]]
                log.append('Отличия от найденных заголовков — '+(', '.join(diff) or 'нет')+'.')
                bonus=8 if not diff else 0
            if abs(m.fps-rate)>.05:log.append('Частота отличается от рабочей оценки. Проверяются кадры.')
            else:bonus+=5
            ids=avc.spread(len(groups))
            good=0
            for k in ids:
                ok,why=probe_group(d,groups[k][:24],cfg,work,stop)
                if ok:good+=1
                elif why:log.append(f'GOP {k+1} не прошла проверку. '+why.splitlines()[0][:175])
            log.append(f'Успешные пробы на исходных кадрах — {good} из {len(ids)}.')
            if good:
                options.append(Candidate(cfg,'Образец '+display,round(300*good/len(ids))+bonus,good,path))
            else:log.append('Образец отклонён по результату декодирования.')
        except (OSError,e.Failure,avc.Bad) as exc:
            log.append('Непригодный образец. '+(str(exc) or 'Некорректный SPS/PPS.'))
    return sorted(options,key=lambda o:o.score,reverse=True)

def isolate(d,groups,cand,work,stop,notify,log):
    """Bisect failures on IDR boundaries. Keep a strictly decodable prefix of a broken GOP."""
    valid=[]
    pieces=[]
    calls=0
    def probe_range(items):
        nonlocal calls
        e.check(stop)
        calls+=1
        if calls>256:return False
        return probe_group(d,items,cand.config,work,stop)[0]
    def visit(i,j):
        if i>=j:return
        notify(f'Проверка групп кадров {i+1}–{j}',.56+.1*i/len(groups))
        if calls>=256:
            log.append(f'Лимит проб GOP. Не проверены группы {i+1}–{j}.')
            return
        frames=[f for g in groups[i:j] for f in g]
        if len(frames)<=2000 and probe_range(frames):
            valid.extend(frames)
            pieces.append((i,j,frames))
        elif j-i>1:
            mid=(i+j)//2
            visit(i,mid);visit(mid,j)
        else:
            lo,hi=0,len(frames)
            while hi>lo+1 and calls<256:
                mid=(lo+hi)//2
                if probe_range(frames[:mid]):lo=mid
                else:hi=mid
            if lo:
                valid.extend(frames[:lo]);pieces.append((i,j,frames[:lo]))
            log.append(f'GOP {i+1}, байты [{frames[0][0]}, {frames[-1][1]}). Пробу прошли {lo} из {len(frames)} кадров-кандидатов, требуется проверка объединения.')
    visit(0,len(groups))
    return valid,pieces

def mux(video,audio,work,target,stop):
    with video.open('rb') as f:
        return r.stream([*r.FF,*e.INPUT,'-protocol_whitelist','file','-f','aac','-i',audio.name,
                         '-map','0:v:0','-map','1:a:0','-c','copy','-movflags','+faststart',str(target)],
                        stop,f,work,folder=work)

def output_dir(folder,stem):
    for i in range(1,10000):
        dest=folder/(stem+'_repaired_parts'+('' if i==1 else f' ({i})'))
        try:
            dest.mkdir()
            return dest
        except FileExistsError:continue
    raise e.Failure('Не удалось выделить папку для фрагментов.')

def strict_check(target,work,stop,notify,log,start,end):
    return r.checked_variant(target,stop,log,lambda title,f:notify('Контроль · '+title,start+(end-start)*f))

def export_extras(result,folder,work,stop,log,frames=True):
    """Export only from a validated result. Private intermediate paths, no overwrite."""
    if result.suffix.lower()!='.mp4':return
    m=e.probe(result,stop)
    if m.audio:
        track=r.audio_rescue(r.Audit(result),work,stop)
        if track:
            track.rename(folder/'audio.m4a')
            log.append('Сохранена проверенная звуковая дорожка.')
    if m.video=='h264':
        raw=work/'video.h264'
        with result.open('rb') as inp:
            code=r.stream([*r.FF,*e.INPUT,'-map','0:v:0','-c:v','copy','-bsf:v','h264_mp4toannexb',
                           '-f','h264',str(raw)],stop,inp,work,folder=work)
        if not code and raw.is_file() and raw.stat().st_size:
            with raw.open('rb') as inp:
                code=r.stream([*r.FF,'-xerror','-err_detect','explode','-f','h264',*e.INPUT,
                               '-fps_mode','passthrough',*r.NULL],stop,inp)
            if not code:
                raw.rename(folder/'video.h264')
                log.append('Сохранён проверенный поток H.264 в формате Annex B.')
    if frames:
        for i,t in enumerate((0,.25,.5,.75,.9)):
            png=work/f'frame-{i+1}.png'
            with result.open('rb') as inp:
                code=r.stream([*r.FF,'-xerror','-ss',str(t*m.duration),*e.INPUT,'-map','0:v:0',
                               '-frames:v','1','-threads:v','1','-update','1',str(png)],stop,inp,work,folder=work)
            if not code and png.exists() and png.stat().st_size:
                with png.open('rb') as inp:
                    code=r.stream([*r.FF,'-xerror',*e.INPUT,*r.NULL],stop,inp)
                if not code:png.rename(folder/png.name)
        log.append('Сохранены контрольные кадры PNG из проверенной записи.')



def save_report(directory,log):
    with (directory/'Отчёт.txt').open('x',encoding='utf-8-sig') as file:
        file.write('\n'.join(log))

class Budget:
    def __init__(self,event,seconds=7200):
        self.event=event
        self.end=time.monotonic()+seconds
    def is_set(self):
        if time.monotonic()>=self.end:
            raise e.Failure('Истёк лимит двух часов на один экспериментальный поиск.')
        return self.event.is_set()
    def wait(self,n):
        return self.event.wait(n)

def recover(path,mode,folder,chosen,stop,notify,gpu,sync,compat,extras,pool=None):
    """Run advanced stages on damaged ISO files. Preserve the existing pipeline for readable containers."""
    path=Path(path)
    choices=refs(chosen)
    level=2 if mode==MAXIMUM else mode
    max_mode=mode==MAXIMUM
    if max_mode and not isinstance(stop,Budget):stop=Budget(stop)
    initial=r.fileinfo(path)
    dest=e.local(folder or path.parent)
    if not dest.is_dir():raise e.Failure('Каталог результата не найден.')
    log=['УГЛУБЛЁННАЯ ПРОВЕРКА · '+path.name, f'Размер оригинала — {initial[0]} байт.']
    def route(reference=None):
        value=r.legacy(path,level,folder,reference,stop,notify,gpu,sync,compat)
        if value.path and extras:
            with tempfile.TemporaryDirectory(prefix='.uvcr-extra-',dir=dest) as tmp:
                directory=output_dir(dest,path.stem)
                notes=[value.report]
                try:export_extras(value.path,directory,Path(tmp),stop,notes)
                except (e.Failure,OSError) as exc:notes.append('Дополнительный экспорт завершён не полностью. '+str(exc))
                notes.append(str(directory))
                save_report(directory,notes)
                value.report='\n'.join(notes)
        return value
    notify('Определение структуры записи',0)
    original=r.Audit(path)
    r.header(original,stop)
    fallback=None
    if original.media or (original.audio_ids and not original.needref):
        fallback=route(choices[0] if len(choices)==1 else None)
        if (not pool or fallback.status==r.OK or original.fmt!='MOV' or
            not original.media or original.media.video!='h264'):return fallback
        log.append(fallback.report)
    if not original.needref and original.fmt not in ('MP4/MOV','MOV'):
        return route()
    ev=salvage.inspect(path,stop)
    if not fallback and ev.changes and not (original.truncated and original.needref and len(ev.changes)==1):
        fixed=route()
        if fixed.path:return fixed
    if ev.codec!='h264':
        salvage.identify(path,ev,stop)
        if ev.codec!='h264':
            result=fallback or route()
            if ev.codec=='hevc' and result.status==r.REF:
                if pool:choices,_=pool.search(path,'hevc',None,0,stop,notify,log)
                for choice in choices[:12]:
                    result=route(choice)
                    if result.path:break
            result.report='\n'.join(log+[result.report])
            return result
    index=ev.index or avc.scan(path,ev,stop,notify)
    log.extend(index.describe())
    groups=segments(index.frames)
    if not groups:
        result=fallback or route(choices[0] if len(choices)==1 else None)
        result.report='\n'.join(log+[result.report])
        return result
    e.space(dest,min(initial[0],128*avc.M))
    with tempfile.TemporaryDirectory(prefix='.uvcr-deep-',dir=dest) as directory,path.open('rb') as f,mmap(f.fileno(),0,access=ACCESS_READ) as d:
        work=Path(directory)
        seq=rb.gaps(d,index)
        model=rb.predict(d,index,seq,stop)
        rate=model[1] if model else 0
        log.append(f'Частота {rate:.5g} кадр/с — гипотеза по чередованию аудио и видео.' if model else 'Достаточной периодичности аудио для оценки FPS не найдено.')
        candidates=[]
        known=None
        if all(k in index.headers for k in (7,8)):
            cfg=(index.headers[7],index.headers[8])
            try:
                known=avc.config(*cfg)
                log.append('Из файла, синтаксис SPS/PPS подтверждён. '+description(known))
                if known['rate']:rate=known['rate']
                samples=[groups[i][:16] for i in avc.spread(len(groups))]
                passed=sum(probe_group(d,s,cfg,work,stop)[0] for s in samples)
                if passed:candidates.append(Candidate(cfg,'Параметры из исходной записи',round(300*passed/len(samples))+25,passed))
            except avc.Bad:
                log.append('SPS и PPS противоречат друг другу. Продолжается поиск.')
        if not rate:
            key=index.params.get('keyint_min','')
            rate=int(key) if key in ('15','24','25','30','50','60') else 25
            log.append(f'Точный FPS утрачен. Условная шкала {rate} кадр/с, возможна другая скорость.')
        library=[]
        if max_mode and not any(c.score>=325 for c in candidates):
            candidates+=adaptive.try_cases(d,index,groups,rate,model,work,stop,notify,log)
        replay=any(c.score>=300 for c in candidates)
        if pool and replay:
            adaptive.note('Проверки на самой записи пройдены. Поиск соседних образцов отложен до оценки результата.')
        if pool and not replay:
            choices,library=pool.search(path,'h264',known,rate if model or known else 0,stop,notify,log)
        ref_options=from_references(d,index,groups,choices,work,stop,notify,log,rate,known,(set(pool.paths+pool.chosen)|{path}) if pool else None) if choices else []
        if not candidates and ref_options and not model and (pool or (not max_mode and len(choices)==1 and not known)):
            for match in ref_options[:3]:
                if pool and not pool.media[match.reference].audio:continue
                previous=route(match.reference)
                if previous.path and previous.path.suffix=='.mp4':
                    previous.report='\n'.join(log+[previous.report])
                    if not pool:return previous
                    checked=r.checked_variant(previous.path,stop,log)
                    if checked and checked.frames>=len(index.frames) and not checked.suspicious and not checked.sync:
                        return previous
                    if checked and (not fallback or checked.frames>getattr(fallback,'verified',0)):
                        previous.verified=checked.frames
                        fallback=previous
        for cfg in library:
            ids=avc.spread(len(groups))
            passes=sum(probe_group(d,groups[i][:24],cfg,work,stop)[0] for i in ids)
            log.append(f'Библиотека параметров · прошли декодирование {passes} из {len(ids)} проб.')
            if passes:
                candidates.append(Candidate(cfg,'Локальная библиотека',round(300*passes/len(ids)),passes))
        if not any(c.score>=300 for c in candidates+ref_options):
            candidates+=propose(d,index,groups,rate,work,stop,notify,log,max_mode)
        candidates+=ref_options
        candidates.sort(key=lambda c:c.score,reverse=True)
        if candidates:log.append('Лучший кандидат по пробам — '+candidates[0].label+'. Итог определяется полным декодированием.')
        attempted=set()
        sound=None
        if model:
            notify('Восстановление и проверка AAC',.55)
            sound=rb.sound(d,seq,model,work,stop,r.stream,log)
            if not sound:log.append('Границы AAC не удалось подтвердить декодером. Звук не подменён.')
        keep=None
        for no,cand in enumerate(candidates):
            if cand.config in attempted:continue
            attempted.add(cand.config)
            notify('Проверка кандидата · '+cand.label,.57)
            log.append(cand.label+' · '+description(avc.config(*cand.config)))
            if (cand.reference or cand.label=='Локальная библиотека') and not model and not known:
                rate=avc.config(*cand.config)['rate'] or rate
            frames=index.frames
            pieces=[]
            for trial in range(4):
                e.check(stop)
                if trial==1:
                    if not max_mode and mode!=2:break
                    frames,pieces=isolate(d,groups,cand,work,stop,notify,log)
                    if not frames or len(frames)==len(index.frames):break
                if trial==2:
                    partial=[k for k,(i,j,g) in enumerate(pieces) if len(g)<sum(len(h) for h in groups[i:j])]
                    if not partial:break
                    trimmed=[(i,j,g[:-1] if k in partial else g) for k,(i,j,g) in enumerate(pieces)]
                    frames=[f for _,_,g in trimmed for f in g]
                    if not frames:break
                    log.append('Проверка с исключением последнего спорного среза каждой неполной группы.')
                if trial==3:
                    whole=[piece for piece in pieces if len(piece[2])==sum(len(g) for g in groups[piece[0]:piece[1]])]
                    if not whole or len(whole)==len(pieces):break
                    pieces=whole
                    frames=[frame for i,j,group in whole for frame in group]
                    log.append('Проба объединения только целых декодируемых GOP без неполных хвостов.')
                name=f'variant-{no}-{trial}'
                video=work/(name+'.mp4')
                try:
                    rb.video_mp4(d,frames,cand.config,rate,video,stop)
                except (avc.Bad,ValueError,OverflowError,rb.struct.error):
                    log.append('Эта конфигурация не даёт однозначного порядка кадров.')
                    continue
                target=video
                if sound and not trial:
                    joined=work/(name+'-av.mp4')
                    if not mux(video,sound,work,joined,stop):target=joined
                result=strict_check(target,work,stop,notify,log,.65,.95)
                if target!=video and (not result or not result.audible or result.sync):
                    log.append('Совмещение со звуком не подтверждено. Проверяется видео отдельно.')
                    target=video
                    result=strict_check(video,work,stop,notify,log,.69,.95)
                if result and result.frames==len(frames):
                    score=(not result.suspicious,result.frames,not result.sync,result.audible,cand.score)
                    if not keep or score>keep[0]:
                        keep=(score,target,result,cand,frames,trimmed if trial==2 else pieces)
                    break
                log.append('Кандидат исключён. Не все видеокадры прошли контроль.')
                video.unlink(missing_ok=True)
                if target!=video:target.unlink(missing_ok=True)
            if keep and keep[2].frames==len(index.frames) and not keep[2].suspicious:break
        if fallback and fallback.path and fallback.path.suffix=='.mp4':
            previous=r.checked_variant(fallback.path,stop,log)
            if previous and (not keep or (not previous.suspicious,previous.frames,not previous.sync,previous.audible)>=keep[0][:4]):
                fallback.report+='\n'+'\n'.join(log[-6:])
                return fallback
        if keep:
            log.append('Скорость воспроизведения приблизительная. Временная шкала восстановлена расчётно.')
            score,target,result,cand,frames,pieces=keep
            if r.fileinfo(path)!=initial:raise e.Failure('Размер или дата изменения оригинала изменились.')
            e.check(stop)
            output=e.publish(target,dest,path.stem+'_repaired')
            job=adaptive.current()
            if job and hasattr(cand,'settings') and len(frames)==len(index.frames) and not result.suspicious and not result.sync and not result.freezes and (not model or result.audible):
                job.remember(output,'MOV','h264',adaptive.features(d,index.frames,model),'avc-grid',cand.settings,
                    ['границы NAL','проверка IDR и POC','пересборка MP4','контроль всех кадров'],
                    'Потеря индекса или заголовков',['недоступны исходные параметры AVC'],result.media.audio)
            if getattr(cand,'settings',{}).get('cabac')==0:
                log.append('CAVLC. Значение QP и цветовые параметры предположительны. Возможны отклонения яркости и цвета.')
            log+=['','ПРОВЕРКА СОХРАНЁННОГО РЕЗУЛЬТАТА',cand.label,result.summary(),
                  f'Успешно декодировано {result.frames} из {len(index.frames)} границ первых срезов. Полное исходное число неизвестно.',
                  'Видеосрезы перенесены без перекодирования. Порядок показа рассчитан по POC. '
                  'Полнота, кадрирование и исходная синхронизация не гарантированы.',r.PART,str(output)]
            if result.audio_ids:
                sound_track=result.tracks[result.audio_ids[0]]
                log.append(f'Начало звука относительно изображения {sound_track.first-result.video.first:+.4f} с. '
                           f'Разность концов {sound_track.end-result.video.end:+.4f} с.')
            parts=output_dir(dest,path.stem)
            try:
                if pieces:
                    for k,(i,j,items) in enumerate(pieces[:128]):
                        if not items:continue
                        frag=work/f'group-{k+1:03}.mp4'
                        try:
                            rb.video_mp4(d,items,cand.config,rate,frag,stop)
                            tested=r.checked_variant(frag,stop,log)
                            if tested and tested.frames==len(items):
                                frag.rename(parts/frag.name)
                                log.append(f'Фрагмент {k+1} · GOP {i+1}–{j}, кадров {tested.frames}.')
                        except avc.Bad:continue
                if extras:
                    notify('Экспорт H.264, звука и отдельных кадров',.96)
                    export_extras(output,parts,work,stop,log)
                if sound and not result.audio_ids:
                    extracted=r.audio_rescue(r.Audit(sound),work,stop)
                    if extracted:
                        extracted.rename(parts/'audio-separate.m4a')
                        log.append('Подтверждённый звук сохранён отдельно, без привязки к удалённым фрагментам.')
            except (OSError,e.Failure) as exc:
                log.append('Экспорт дополнительных материалов ограничен. '+str(exc))
            finally:
                log.append('Папка материалов — '+str(parts))
                save_report(parts,log)
            return r.Result(r.PART,'\n'.join(log),output)
        if sound and not keep and not fallback:
            track=r.audio_rescue(r.Audit(sound),work,stop)
            if track:
                fallback=r.Result(r.PART,'Удалось сохранить звук.',e.publish(track,dest,path.stem+'_repaired'))
        if pool and replay and not fallback:
            adaptive.note('Полная проверка не подтвердила предварительные пробы. Ищем локальные образцы.')
            choices,_=pool.search(path,'h264',known,rate,stop,notify,log)
            if choices:
                alternate=recover(path,2,folder,choices,stop,notify,gpu,sync,compat,extras)
                alternate.report='\n'.join(log+[alternate.report])
                return alternate
        if extras:
            parts=output_dir(dest,path.stem)
            raw=work/'unverified.h264'
            write_raw(d,index.frames,None,raw,stop)
            unconfirmed=parts/'Не проверено'
            unconfirmed.mkdir()
            raw.rename(unconfirmed/'unverified.h264')
            log+=['Сохранён сырой поток без подтверждённых SPS/PPS. Это материал для анализа, воспроизведение не подтверждено.',str(parts)]
            save_report(parts,log)
        result=fallback or route()
        result.report='\n'.join(log+[result.report])
        return result
