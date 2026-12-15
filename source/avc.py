"""Bounded AVC RBSP and ISO BMFF analysis. Untrusted offsets never address writable source data."""
import re
from collections import Counter
from dataclasses import dataclass,field
from mmap import mmap,ACCESS_READ
from math import ceil
import engine as e

M=1024**2
START=b'\0\0\0\1'
class Bad(ValueError): pass
def check(ok):
    if not ok:
        raise Bad()

class Bits:
    def __init__(self,data):
        self.b=re.sub(b'\0\0\x03(?=[\x00-\x03])',b'\0\0',data)
        self.n=0
    def read(self,n=1):
        check(0<=n<=64 and self.n+n<=len(self.b)*8)
        start=self.n//8
        self.n+=n
        end=(self.n+7)//8
        return (int.from_bytes(self.b[start:end],'big')>>(8*end-self.n))&((1<<n)-1)
    def ue(self,limit=2**24):
        zeros=0
        while not self.read():
            zeros+=1
            check(zeros<31)
        value=(1<<zeros)-1+self.read(zeros)
        check(value<=limit)
        return value
    def se(self):
        val=self.ue()
        return (val+1)//2 if val&1 else -val//2

def scaling(b,n):
    last=next_scale=8
    for _ in range(n):
        if next_scale:
            next_scale=(last+b.se()+256)%256
        last=next_scale or last

def end_bits(b):
    check(1<=len(b.b)*8-b.n<=8 and b.read()==1)
    check(b.read(len(b.b)*8-b.n)==0)

def more(b):
    n=len(b.b)*8-b.n
    return n>8 or not n or (b.b[-1]&((1<<n)-1))!=1<<(n-1)

def hrd(b):
    count=1+b.ue(31)
    b.read(8)
    for i in range(count):
        b.ue(2**30);b.ue(2**30);b.read()
    b.read(20)

def sps(nal):
    check(5<len(nal)<65536 and nal[0] in (39,71,103))
    b=Bits(nal[1:])
    profile=b.read(8)
    check(profile in (44,66,77,83,86,88,100,110,118,122,128,134,135,138,139,144,244))
    check(not b.read(8)&3)
    level=b.read(8)
    check(level in (9,10,11,12,13,20,21,22,30,31,32,40,41,42,50,51,52,60,61,62))
    idx=b.ue(31)
    chroma=1
    if profile not in (66,77,88):
        chroma=b.ue(3)
        if chroma==3: check(not b.read())
        b.ue(6); b.ue(6); b.read()
        if b.read():
            for j in range(12 if chroma==3 else 8):
                if b.read():scaling(b,16 if j<6 else 64)
    nb=b.ue(12)+4
    poc=b.ue(2)
    pb=0
    if poc==0:pb=b.ue(12)+4
    if poc==1:
        b.read();b.se();b.se()
        for _ in range(b.ue(255)):b.se()
    refs=b.ue(16)
    b.read()
    w=(1+b.ue(511))*16
    h=(1+b.ue(511))*16
    progressive=b.read()
    if not progressive:
        h*=2
        b.read()
    b.read()
    if b.read():
        w-=(b.ue()+b.ue())*(2 if chroma in (1,2) else 1)
        h-=(b.ue()+b.ue())*(2 if chroma==1 else 1)*(2-progressive)
    check(16<=w<=8192 and 16<=h<=8192 and w*h<=36_000_000)
    rate=0
    if b.read():
        if b.read() and b.read(8)==255:b.read(32)
        if b.read():b.read()
        if b.read():
            b.read(4)
            if b.read():b.read(24)
        if b.read():b.ue(5);b.ue(5)
        if b.read():
            units=b.read(32);scale=b.read(32);fixed=b.read()
            if units and 1<=scale/(2*units)<=240:rate=scale/(2*units)
        nalhrd=b.read()
        if nalhrd:hrd(b)
        vclhrd=b.read()
        if vclhrd:hrd(b)
        if nalhrd or vclhrd:b.read()
        b.read()
        if b.read():
            b.read()
            for _ in range(4):b.ue(16)
            check(b.ue(16)<=b.ue(16))
    end_bits(b)
    return dict(chroma=chroma,width=w,height=h,profile=profile,level=level,sid=idx,frame_bits=nb,poc_bits=pb,
                rate=rate,progressive=progressive,refs=refs)

def pps(nal,chroma=1):
    check(3<=len(nal)<65536 and nal[0] in (40,72,104))
    b=Bits(nal[1:])
    pid=b.ue(255);sid=b.ue(31)
    entropy=b.read();b.read()
    check(b.ue(7)==0)
    b.ue(31);b.ue(31);b.read();check(b.read(2)<=2)
    start=b.n
    qp=26+b.se();check(-36<=qp<=51)
    end=b.n
    check(abs(b.se())<=26 and abs(b.se())<=12)
    b.read(3)
    if more(b):
        transform=b.read()
        if b.read():
            for j in range(6+(6 if chroma==3 else 2)*transform):
                if b.read():scaling(b,16 if j<6 else 64)
        check(abs(b.se())<=12)
    end_bits(b)
    return dict(qp_range=(start,end),pid=pid,psid=sid,cabac=entropy,qp=qp)

def config(s,p):
    c=sps(s)
    c.update(pps(p,c['chroma']))
    check(c['sid']==c['psid'])
    return c

def slice_header(nal,c=None):
    check(len(nal)>3 and nal[0]&31 in (1,5) and nal[0]<128)
    key=(nal[0]&31)==5
    b=Bits(nal[1:32])
    first=b.ue(262143)
    kind=b.ue(9)%5
    pid=b.ue(255)
    check(not key or (kind in (2,4) and nal[0]&96))
    if not c:return first,kind,pid
    check(c['pid']==pid and c['progressive'] and first<ceil(c['width']/16)*ceil(c['height']/16))
    num=b.read(c['frame_bits'])
    if key:
        check(num==0)
        b.ue(65535)
    poc=b.read(c['poc_bits']) if c['poc_bits'] else 0
    return first,kind,pid,num,poc

def sei(nal):
    check(nal[0]==6)
    b=Bits(nal[1:]).b
    at=0
    while at<len(b)-1:
        values=[]
        for j in range(2):
            v=0
            while at<len(b) and b[at]==255:
                v+=255;at+=1
            check(at<len(b))
            values.append(v+b[at]);at+=1
        t,size=values
        check(at+size<=len(b))
        if t==5 and size>=16 and b[at:at+16].hex()=='dc45e9bde6d948b7962cd820d923eeef':
            payload=b[at+16:at+size]
            if payload.startswith(b'x264 - core') and b'options:' in payload:
                return {k.decode():v.decode() for k,v in re.findall(rb'(\w+)=(-?[\d.]+)',payload)}
        at+=size
    check(at==len(b)-1 and b[at]==128)
    return {}

@dataclass
class Index:
    path:object
    prefix:int=0
    frames:list=field(default_factory=list)
    headers:dict=field(default_factory=dict)
    params:dict=field(default_factory=dict)
    holes:list=field(default_factory=list)
    boxes:Counter=field(default_factory=Counter)
    nals:Counter=field(default_factory=Counter)
    rejects:int=0
    last:int=0
    ranges:list=field(default_factory=list)
    log:list=field(default_factory=list)
    sets:dict=field(default_factory=dict)
    breaks:list=field(default_factory=list)
    def describe(self):
        key=sum(x[2] for x in self.frames)
        return ['Структуры ISO BMFF с допустимой длиной — '+(', '.join(f'{k} × {v}' for k,v in self.boxes.most_common(24)) or 'не найдены'),
                f'Границы первых срезов AVC до декодирования — {len(self.frames)}, IDR — {key}. '+('Annex B.' if self.prefix==0 else f'AVCC, длина префикса {self.prefix} байт.' if self.prefix>0 else 'Разметка AVC не подтверждена.'),
                'Типы NAL по проверенным начальным полям — '+', '.join(f'{k} × {v}' for k,v in sorted(self.nals.items())),
                f'Отброшено сомнительных границ — {self.rejects}.',
                *[f'Нулевая область [{a}, {b}), {b-a} байт.' for a,b in self.holes[:100]],
                *self.log]

def integer(d,i,w=4):
    return int.from_bytes(d[i:i+w],'big')

def binary(index,d,stop,notify):
    markers=re.compile(rb'ftyp|mdat|moov|moof|mvhd|trak|stbl|stco|stsz|co64|stsd|stts|ctts|stss|stsc|trun|tfhd|traf|avcC|avc1|mp4a|esds|sidx|mfra|hdlr|mdia|udta|free|mvex|trex|tkhd|mdhd|sgpd|sbgp')
    zeros=re.compile(b'\0{4096,}')
    damaged=Counter()
    for pos in range(0,len(d),2*M):
        e.check(stop)
        notify('Проверка атомов и пустых участков',.13*pos/len(d))
        end=min(len(d),pos+2*M)
        for hit in zeros.finditer(d,pos,end):
            a,b=hit.span()
            if index.holes and index.holes[-1][1]==a:index.holes[-1]=(index.holes[-1][0],b)
            else:index.holes.append((a,b))
            if len(index.holes)>64000:raise e.Failure("Слишком много разрывов для проверки за один проход.")
        if any(a<=pos and b>=end for a,b in index.holes[-1:]): continue
        for match in markers.finditer(d,pos,min(len(d),end+3)):
            i=match.start()
            if i<4 or i>=end:continue
            kind=match.group().decode('ascii')
            size=integer(d,i-4)
            if size==1:size=integer(d,i+4,8)
            if size<8 or size>len(d)-i+4:
                damaged[kind]+=1
                continue
            if kind in ('stbl','trak','moov','moof','mdia') and (size<16 or not 8<=integer(d,i+4)<=size-8):
                damaged[kind]+=1
                continue
            if kind in ('stco','co64','stts','ctts','stss','stsc'):
                unit={'stco':4,'co64':8,'stts':8,'ctts':8,'stss':4,'stsc':12}[kind]
                if size!=16+unit*integer(d,i+8):
                    damaged[kind]+=1
                    continue
            if kind=='stsz' and (size<20 or size!=20+(0 if integer(d,i+8) else 4*integer(d,i+12))):
                damaged[kind]+=1
                continue
            index.boxes[kind]+=1
    if damaged:index.log.append('Сигнатуры без подтверждённых границ — '+', '.join(damaged.most_common()[i][0] for i in range(min(25,len(damaged))))+'.')
    for lo,hi in index.ranges:
        index.last=max(index.last,hi)
    for a,b in index.holes:
        if a<index.last<=b:index.last=a

def header(index,d,l,h):
    if h-l>65535:return
    unit=d[l:h]
    t=unit[0]&31
    try:
        if t==7:sps(unit)
        elif t==8:pps(unit)
        elif t==6:
            settings=sei(unit)
            if settings:index.params=settings
        elif t==9:check(len(unit)==2 and unit[1]&31==16)
        else:return
        index.nals[t]+=1
        if t in (7,8) and len(index.sets)<48:
            record=sps(unit) if t==7 else pps(unit)
            index.sets[t,record.get('pid',record.get('sid'))]=unit
            for (typ,pid),p in list(index.sets.items()):
                if typ==8 and (7,pps(p)['psid']) in index.sets:
                    s=index.sets[7,pps(p)['psid']]
                    config(s,p)
                    index.headers.update({7:s,8:p})
    except Bad:
        index.rejects+=1

VCL=re.compile(rb'[\x01\x21\x41\x61\x25\x45\x65][\x80-\xff]')
OTHERS=re.compile(rb'[\x67\x68\x06\x09]')
ANNEX=re.compile(rb'\x00\x00\x00?\x01')
def units(d,start,end,prefix,stop):
    if prefix==0:
        q=None
        for i in range(start,end,M):
            e.check(stop)
            for hit in ANNEX.finditer(d,i,min(end,i+M+3)):
                if hit.start()>=i+M or (q is not None and hit.start()<q):continue
                if q is not None and hit.start()>q:yield q,hit.start()
                q=hit.end()
        if q is not None and q<end:yield q,end
        return
    # Search all byte alignments, with cheap rejection before parsing the RBSP.
    match=re.compile((b'\x00' if prefix==4 else b'')+b'.'*min(prefix,3)+
                     rb'(?:[\x01\x21\x41\x61\x25\x45\x65][\x80-\xff]|\x67[\x42\x4d\x58\x64\x6e\x7a\xf4]|\x68[\x80-\xff]|\x06\x05|\x09)',re.S)
    j=start
    while j<end:
        e.check(stop)
        limit=min(end,j+M)
        while j<limit:
            m=match.search(d,j,min(end,limit+prefix+2))
            if not m:
                j=limit
                break
            pos=m.start()
            j=pos+1
            a=pos+prefix
            n=integer(d,pos,prefix)
            if n<2 or a+n>end or n>12*M:continue
            if (d[a]&31) in (7,8,9) and n>512:continue
            if d[a]==6 and n>8192:continue
            if d.find(b'\0\0\1',a,a+n)>=0 or d.find(b'\0\0\0',a,a+n)>=0:continue
            yield a,a+n
            # Consecutive VCL lengths can be followed directly. Require two
            # independent forward links before skipping the interior of a slice.
            if prefix>=2 and d[a]&31 in (1,5):
                try:
                    pid=field(d,a,a+n)[0]
                    at=a+n
                    for _ in range(2):
                        v=at+prefix
                        size=integer(d,at,prefix)
                        check(5<=size<=12*M and v+size<=end and d[v]<128 and d[v]&31 in (1,5))
                        check(field(d,v,v+size)[0]==pid)
                        at=v+size
                    j=a+n
                except Bad:pass

def field(d,a,b):
    bits=Bits(d[a+1:min(b,a+18)])
    check(bits.ue()==0)
    kind=bits.ue(9)
    pid=bits.ue(255)
    key=d[a]&31==5
    check(kind%5<=2 and (not key or (kind%5==2 and d[a]&96)))
    return pid,kind,bits.read(4)

def scan_range(index,d,lo,hi,prefix,stop):
    # Collect alternatives before resolving overlaps. An accidental match inside
    # AAC must never advance the input cursor beyond a real sample boundary.
    items=[]
    for m,(a,b) in enumerate(units(d,lo,hi,prefix,stop)):
        if m%512==0:e.check(stop)
        typ=d[a]&31
        if typ not in (1,5):
            header(index,d,a,b)
            continue
        try:
            check(b-a>=5)
            pid,kind,num=field(d,a,b)
            if typ==5:check(num==0 and b-a>=12)
            items.append((a,b,typ==5,pid,kind,num))
            if len(items)>750000:raise e.Failure('Превышен лимит разметки срезов.')
        except Bad:index.rejects+=1
    if not items:return
    pid=Counter(x[3] for x in items).most_common(1)[0][0]
    if index.headers.get(8):
        try:pid=pps(index.headers[8])['pid']
        except Bad:pass
    selected=[v for v in items if v[3]==pid]
    # Recognize regular multiplexing by the repeated first byte after the NAL.
    # This can also be the leading zero of the next length/start code.
    ends=Counter(d[b] for a,b,*_ in selected if b<hi)
    common,n=ends.most_common(1)[0] if ends else (-1,0)
    multiplex=len(selected)>=40 and n>=.90*len(selected) and common>0
    start_positions={a-prefix for a,*_ in selected} if multiplex else set()
    # A sequence of exact length links on both sides carries more information
    # than a start-like bit pattern inside an existing slice. Resolve these
    # conflicts before the local frame_num tie breaker.
    locked=set()
    if prefix:
        forward={}
        for a,b,key,_,kind,num in reversed(selected):
            forward[a]=1+forward.get(b+prefix,0)
        backward={}
        for a,b,key,_,kind,num in selected:
            left=backward.get(a-prefix,0)
            backward[b]=max(left+1,backward.get(b,0))
            if left+forward[a]>=4:locked.add(a)
        del forward,backward
    chain=[]
    conflicts=0
    for a,b,key,_,kind,num in selected:
        if index.params and (kind<5 or pid!=0):continue
        if multiplex and b<hi and d[b]!=common and b not in start_positions:continue
        if a in locked:
            while chain and a-prefix<chain[-1][1] and chain[-1][0] not in locked:
                chain.pop()
                conflicts+=1
        if chain and a-prefix<chain[-1][1]:
            if chain[-1][0] in locked:
                conflicts+=1
                continue
            if b<=chain[-1][1]:continue
            if len(chain)>1 and (a-prefix==chain[-2][1] or
                    (num==(chain[-2][3]+1)%16 and chain[-1][3]!=num)):
                chain.pop()
            else:continue
        if not chain and not key:continue
        chain.append((a,b,key,num))
    if conflicts and len(index.log)<32:
        index.log.append(f'Цепочки точных длин защищены от перекрытий. Отклонено конфликтов — {conflicts}.')
    index.rejects+=len(items)-len(chain)
    for a,b,key,num in chain:
        index.frames.append((a,b,key))
        index.nals[5 if key else 1]+=1

def spread(n,count=12):
    return sorted({round(k*(n-1)/max(1,count-1)) for k in range(count)}) if n else []

def evidence_score(test,d,w,declared):
    frames=test.frames
    if not frames:return 0
    cfg=None
    if 7 in test.headers and 8 in test.headers:
        try:cfg=config(test.headers[7],test.headers[8])
        except Bad:pass
    longest=run=contig=links=0
    prev=None
    for a,b,key in frames:
        pid,kind,num=field(d,a,b)
        if cfg and pid!=cfg['pid']:continue
        if prev:
            end,last,ref=prev
            adjacent=a-end in ((w,) if w else (3,4))
            sequence=not key and num==(last+ref)%16
            run=run+1 if sequence or (key and adjacent) else 0
            longest=max(longest,run)
            contig=contig+1 if adjacent else 0
            links=max(links,contig)
        prev=b,num,int(bool(d[a]&96))
    # Short lengths have a high chance of occurring inside payload. Require a
    # valid decoder record or an uninterrupted chain with consistent frame_num.
    if w==1 and not (cfg and (declared or links>=2)):return 0
    if not (cfg or test.params or longest>=4 or (links>=4 and longest>=2)):return 0
    if w in (2,3) and not (cfg or test.params or links>=3 or longest>=8):return 0
    return 100*bool(cfg)+80*bool(test.params)+50*declared+min(longest,24)+min(links,24)

def scan(path,ev,stop,notify):
    result=Index(path,prefix=-1,ranges=ev.spans)
    with path.open('rb') as f,mmap(f.fileno(),0,access=ACCESS_READ) as d:
        binary(result,d,stop,notify)
        ranking=[]
        declared=ev.lengths.get('h264')
        if ev.fragment_samples:
            counts=Counter()
            for i in spread(len(ev.fragment_samples),128):
                a,b=ev.fragment_samples[i]
                for width in (1,2,3,4):
                    if b-a>width+5 and integer(d,a,width)==b-a-width and d[a+width] in (1,33,65,101):
                        try:field(d,a+width,b)
                        except Bad:continue
                        counts[width]+=1
            if counts and counts.most_common(1)[0][1]>=3:
                declared=counts.most_common(1)[0][0]
                result.log.append(f'Границы trun согласуются с префиксом {declared} байт.')
        for w in dict.fromkeys((declared or 4,4,0,2,3,1)):
            test=Index(path,headers=dict(ev.params['h264']))
            for lo,hi in ev.spans[:12]:
                budget=min(hi-lo,768*1024)
                if budget<=0:continue
                for shift in spread(1+hi-lo-budget,3):
                    scan_range(test,d,lo+shift,lo+shift+budget,w,stop)
                    if len(test.frames)>80:break
                if test.frames:break
            score=evidence_score(test,d,w,declared==w)
            if score:ranking.append((score,w))
            if score and (declared==w or w in (4,0) and (test.params or test.headers)):break
        if not ranking:
            result.log.append('Нет согласованной последовательности AVC. Отдельные совпадения исключены.')
            return result
        result.prefix=max(ranking)[1]
        result.headers.update(ev.params['h264'])
        for lo,hi in ev.spans:
            if result.last<=lo:break
            notify('Разбор заголовков NAL и границ кадров',.14)
            scan_range(result,d,lo,min(hi,result.last),result.prefix,stop)
            if len(result.frames)>750000:raise e.Failure('Лимит разметки срезов.')
        if result.params:result.log.append('Подтверждена запись настроек x264 в SEI.')
        if result.frames and result.holes:
            # Drop orphaned predicted slices across a confirmed hole in a NAL,
            # until a new independently decodable random access point.
            keep=[]
            skip=False
            holes=iter(result.holes)
            gap=next(holes,None)
            for a,b,key in result.frames:
                while gap and gap[1]<=a:
                    if keep and keep[-1][1]<=gap[0] and gap[0]-keep[-1][1]<16*1024*1024:
                        skip=True
                        result.breaks.append((len(keep),gap[0]))
                    gap=next(holes,None)
                if key:skip=False
                if not skip:keep.append((a,b,key))
            if len(keep)!=len(result.frames):result.log.append(f'После разрыва до новой точки входа исключено срезов — {len(result.frames)-len(keep)}.')
            result.frames=keep
            result.nals[1]=sum(not key for _,_,key in keep)
            result.nals[5]=sum(key for _,_,key in keep)
        return result

def order(d,frames,params):
    pairs=[]
    result=[]
    def finish_group():
        check(len(set(pairs))==len(pairs))
        positions={v:len(result)+i for i,v in enumerate(sorted(pairs))}
        result.extend(positions[x] for x in pairs)
        pairs.clear()
    base=0
    cycle=1<<(params['poc_bits']-1) if params['poc_bits'] else 0
    for i,(l,h,key) in enumerate(frames):
        first,kind,pid,num,poc=slice_header(d[l:min(h,l+32)],params)
        check(first==0)
        if key:
            if pairs:finish_group()
            base=i
        offset=((base+poc//2-i+cycle//2)%cycle-cycle//2) if cycle else 0
        check(abs(offset)<=16)
        pairs.append(i+offset)
    finish_group()
    return result
