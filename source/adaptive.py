"""Adaptive Video Recovery Engine. Declarative cases, verified replay, bounded audit trail."""
import threading,time,json,re,subprocess,os,uuid
from pathlib import Path
_local=threading.local()
MAX_LOG=1480000

def current():
    return getattr(_local,'job',None)

def note(message):
    job=current()
    if job:job.log(message)

def record(cmd,code,err=''):
    job=current()
    if not job:return
    job.calls+=1
    job.last=(code,err)
    args=[Path(str(cmd[0])).name]
    for token in cmd[1:]:
        value=str(token)
        if os.path.isabs(value):value='<рабочая папка>/'+Path(value).name
        args.append(value)
    msg=subprocess.list2cmdline(args)
    job.log(f'#{job.calls}  {msg}\nКод завершения {code}'+('\n'+err.strip()[:620] if err.strip() else ''))

def entries(path):
    try:
        if path.stat().st_size>512000:return []
        data=json.loads(path.read_text(encoding='utf-8-sig'))
        return [v for v in data[:128] if isinstance(v,dict) and isinstance(v.get('parameters'),dict)
                and isinstance(v.get('match'),dict) and isinstance(v.get('codecs'),list)
                and isinstance(v.get('id'),str) and isinstance(v.get('method'),str)] if isinstance(data,list) else []
    except (OSError,ValueError,RecursionError):return []

def match_cases(container,codec,features):
    j=current()
    if not j:return []
    return [v for v in j.cases if v.get('container')==container and codec in v['codecs']
            and all(features.get(k)==val for k,val in v['match'].items())]

class Job:
    def __init__(self,root):
        self.root=root
        self.start=time.monotonic()
        self.calls=0
        self.last=(0,'')
        self.size=0
        self.lines=[]
        self.pending=[]
        self.learned=entries(root/'solutions.json') if root else []
        self.cases=self.learned+entries(Path(__file__).with_name('scenarios.json'))
        self.log(f'Adaptive Video Recovery Engine · загружено сценариев {len(self.cases)}')
    def log(self,line):
        if self.size>=MAX_LOG:return
        msg=f'[{time.monotonic()-self.start:.2f} с] '+str(line)[:4500]
        self.lines.append(msg)
        self.size+=len(msg)
        if self.size>=MAX_LOG:self.lines.append('Достигнут лимит подробного журнала. Итог приведён отдельно.')
    def remember(self,path,container,codec,match,method,params,steps,damage,errors,audio):
        item=dict(id='local-'+method,container=container,codecs=[codec,*audio],match=match,method=method,
            parameters=params,steps=steps,verify=['декодирование','изображение','пакеты и длительность',
            'перемотка','звук при наличии','строгая проверка'],damage=damage,errors=errors)
        self.pending.append((path,item))
    def finish(self,value):
        import smart
        if self.root and value.path:
            selected=[item for path,item in self.pending if path==value.path]
            if selected:
                try:
                    old=entries(self.root/'solutions.json')
                    smart.store(self.root,'solutions.json',(selected+[v for v in old if v not in selected])[:64])
                    self.log('Сохранён подтверждённый сценарий выбранной копии. При повторе обязательна новая проверка.')
                except Exception as ex:self.log('Запись сценария недоступна. '+str(ex))
        self.log(f'Результат — {value.status}. Вызовов инструментов — {self.calls}.')
        value.report=value.report+'\n\nХОД ВОССТАНОВЛЕНИЯ\n'+'\n'.join(self.lines)
        value.trace=''
        if self.root:
            try:
                import engine as e
                directory=self.root/'Reports'
                directory.mkdir(exist_ok=True)
                e.local(directory)
                e.space(directory,len(value.report)*4)
                file=directory/(time.strftime('%Y%m%d-%H%M%S-')+uuid.uuid4().hex[:10]+'.txt')
                with file.open('x',encoding='utf-8-sig') as f:f.write(value.report)
                value.trace=file.name
            except (OSError,e.Failure):value.report+='\nЖурнал доступен в окне до закрытия.'
        return value

def execute(fn,path,mode,folder,reference,stop,notify,gpu,sync,compat,extras):
    import engine as e,repair as r
    import smart
    root=(reference.root if isinstance(reference,smart.Pool) else None) or getattr(stop,'storage',None)
    job=Job(root)
    previous=current()
    _local.job=job
    try:
        job.log('Режим — '+(r.MODES[mode] if mode>=0 else 'Диагностика'))
        last=['']
        def step(label,f):
            if last[0]!=label:
                job.log(label)
                last[0]=label
            notify(label,f)
        try:
            result=fn(path,mode,folder,reference,stop,step,gpu,sync,compat,extras)
        except e.Cancelled:
            job.finish(r.Result('Отменено','Обработка прервана пользователем.'))
            raise
        except (e.Failure,OSError,MemoryError,ValueError,OverflowError) as err:
            result=r.Result(r.FAIL if mode>=0 else 'Ошибка проверки',str(err) or 'Недостаточно ресурсов.')
        return job.finish(result)
    finally:_local.job=previous

def features(d,frames,model):
    import avc
    ids=avc.spread(len(frames),256)
    ip=all(d[frames[i][0]]&96 and avc.field(d,*frames[i][:2])[1]%5 in (0,2) for i in ids)
    dense=sum(i==0 or frames[i][0]-frames[i-1][1] in (1,2,3,4) for i in ids)>=.94*len(ids)
    return dict(intra_p=ip,dense=dense,audio=bool(model))

def grid_options(row):
    p=row['parameters']
    if not all(type(p.get(k)) is int for k in ('width','height','qp','ref','cabac','bframes','8x8dct')):return
    if not (16<=p['width']<=4096 and 16<=p['height']<=4096 and p['height']*p['width']<=9437184
            and 0<=p['qp']<=51 and 1<=p['ref']<=16 and 0<=p['bframes']<=16):return
    opts={k:str(p[k]) for k in ('ref','cabac','bframes','8x8dct','psy','weightp','weightb','b_pyramid','keyint')
          if k in p and type(p[k]) is int and 0<=p[k]<=10000}
    return p['width'],p['height'],p['qp'],opts

def try_cases(d,index,groups,rate,model,work,stop,notify,log):
    """Treat a stored profile as a hypothesis. Reject silent truncation to a shorter grid."""
    import avc,deep,engine as e
    signals=features(d,index.frames,model)
    log.append(f'Структура AVC · только I/P {signals["intra_p"]}, соседние выборки {signals["dense"]}, модель AAC {signals["audio"]}.')
    tested=set()
    ids=avc.spread(len(groups))
    for row in match_cases('MOV','h264',signals):
        if row['method']!='avc-grid':continue
        parsed=grid_options(row)
        if not parsed:continue
        width,height,qp,opts=parsed
        if index.params and any(k in index.params and index.params[k]!=opts[k] for k in ('cabac','bframes','8x8dct')):continue
        key=(width,height,qp,tuple(sorted(opts.items())))
        if key in tested:continue
        if len(tested)>=4:break
        tested.add(key)
        e.check(stop)
        notify('Проверка локального сценария',.24)
        note(f'Совпала структура, сценарий {row["id"]} · {key}. Проверяем данные оригинала.')
        def make(h):
            pair=deep.render_config(width,h,rate,opts,stop)
            return deep.change_qp(pair,qp) if pair else None
        cfg=make(height)
        if not cfg:continue
        passed=[]
        for i in ids:
            ok,why=deep.probe_group(d,groups[i][:24],cfg,work,stop)
            if ok:passed.append(i)
            elif why:note(f'Не прошла группа {i+1}. '+why[:180])
            if not passed and ids.index(i)>=3:break
        if not passed:
            note('Декодирование не подтверждено. Переход к другой конфигурации.')
            continue
        larger=make(height+16)
        if not larger or any(deep.probe_group(d,groups[i][:3],larger,work,stop)[0] for i in passed[:2]):
            note('Декодер принимает большую высоту. Вероятно, часть изображения обрезана. Переходим к уточнению сетки.')
            continue
        n=len(passed)
        log.append(f'Сценарий {row["id"]} · {width}×{height}. Декодированы группы {n} из {len(ids)}. Проверена верхняя граница высоты.')
        candidate=deep.Candidate(cfg,'Проверенный сценарий '+row['id'],round(300*n/len(ids))+12,n)
        candidate.settings=dict(width=width,height=height,qp=qp,**{k:int(v) for k,v in opts.items()})
        return [candidate]
    return []

def stage_id(stage):
    _,pre,post,lossy,only=stage
    if only:return 'elementary' if 'mpegvideo' in pre else 'video'
    if '-f' in pre:return 'demux'
    if not lossy:return 'discard' if '-err_detect' in pre else 'timestamps' if pre else 'copy'
    if '-err_detect' in pre and 'explode' in pre:return 'strict'
    if '-c:v' in post and 'copy' in post:return 'audio'
    if '-c:a' in post and 'copy' in post:return 'picture'
    return 'recode'

class Planner:
    def __init__(self,source,steps):
        self.source=source
        self.features=dict(damaged=bool(source.truncated or source.errors or source.incomplete),
             index=bool(source.badindex),time=bool(source.timebad),sync=bool(source.sync))
        self.steps=list(steps)
        self.failed=set()
        self.reason='Сначала проверяем сохранность пакетов без перекодирования.'
        self.preferred=[]
        self.audio=False
        self.clock=source.timebad
        self.bad=bool(source.errors)
        if source.media:
            self.preferred=[v['method'] for v in match_cases(source.fmt,source.media.video,self.features)]
        note(f'Контейнер {source.fmt}, состояние {self.features}. Приоритеты по подтверждённым случаям — {self.preferred}.')
    def take(self):
        def rank(step):
            key=stage_id(step)
            if key=='copy':return 1000
            points=15 if not step[3] else 0
            if key in self.preferred:points+=30
            if self.clock and key=='timestamps':points+=50
            if self.audio and key=='audio':points+=60
            if self.bad and key in ('strict','discard'):points+=18
            if self.bad and key=='recode':points+=16
            if key=='video':points-=12
            if key=='elementary':points-=10
            if key=='demux' and not self.source.media:points+=45
            return points
        stage=max(self.steps,key=rank)
        self.steps.remove(stage)
        note('Выбран метод «'+stage[0]+'». '+self.reason)
        return stage
    def feedback(self,stage,reason,code,detail=''):
        import repair as r
        self.failed.add(stage_id(stage))
        self.reason=reason
        if r.TIMES.search(detail):self.clock=True
        if r.BAD.search(detail):self.bad=True
        if re.search('audio|aac|mp2|mp3|sound',detail,re.I):self.audio=True
        note(f'Оценка {stage_id(stage)}, код {code}. '+reason)



def redact(text,source,target=None):
    """Remove local paths and filenames from exported diagnostics."""
    for p in (source,target):
        if p:
            p=Path(p)
            text=text.replace(str(p.parent),'[локальная папка]').replace(p.name,'[запись]'+p.suffix)
            if len(p.stem)>3:text=text.replace(p.stem,'[запись]')
    text=re.sub(r'(?im)^[^\n]*[A-Z]:[\\/][^\n]*$','[локальный путь скрыт]',text)
    return re.sub(r'(Образец \d+ · ).*?( · [a-z0-9]+, )',r'\1[имя скрыто]\2',text)
