"""MP4 sample tables and conservatively framed raw stereo AAC."""
from pathlib import Path
from fractions import Fraction
from itertools import groupby,combinations
from collections import Counter
import re,struct,statistics,subprocess as sp
import engine as e
import avc

def u(n):return struct.pack('>I',n)
def h(n):return struct.pack('>H',n)
def box(tag,*args):
    payload=b''.join(args)
    return u(8+len(payload))+tag+payload
def full(tag,*args,flags=0):
    return box(tag,u(flags),*args)
def array(nums):
    return struct.pack('>'+str(len(nums))+'I',*nums)
def table(tag,entries):
    return full(tag,u(len(entries)),array([j for row in entries for j in row]))
def pack_runs(seq):
    return [(sum(1 for _ in group),x) for x,group in groupby(seq)]

MATRIX=array([65536,0,0,0,65536,0,0,0,1<<30])
def video_mp4(d,frames,config,rate,target,stop):
    """AVCC with one video track. Preserve slice bytes, record composition order separately."""
    s,p=config
    meta=avc.config(s,p)
    w,y=meta['width'],meta['height']
    indexes=avc.order(d,frames,meta)
    delta=[v-i for i,v in enumerate(indexes)]
    shift=-min(delta)
    freq=Fraction(rate).limit_denominator(1001)
    timescale=freq.numerator*100
    step=freq.denominator*100
    duration=step*len(frames)
    ms=round(1000*duration/timescale)
    ftyp=box(b'ftyp',b'isom',u(512),b'isomiso2avc1mp41')
    mvhd=full(b'mvhd',array([0,0,1000,ms,65536]),h(256),bytes(10),MATRIX,bytes(24),u(2))
    tkhd=full(b'tkhd',array([0,0,1,0,ms]),bytes(16),MATRIX,u(w<<16),u(y<<16),flags=7)
    edit=box(b'edts',full(b'elst',array([1,ms,shift*step,65536])))
    mdhd=full(b'mdhd',array([0,0,timescale,duration]),h(0x55c4),h(0))
    hdlr=full(b'hdlr',u(0),b'vide',bytes(12),b'VideoHandler\0')
    dinf=box(b'dinf',full(b'dref',u(1),full(b'url ',flags=1)))
    avcc=box(b'avcC',b'\x01'+s[1:4]+b'\xff\xe1'+h(len(s))+s+b'\1'+h(len(p))+p)
    desc=box(b'avc1',bytes(6),h(1),bytes(16),h(w),h(y),array([72<<16,72<<16,0]),h(1),bytes(32),h(24),h(65535),avcc)
    sizes=[hi-lo+4 for lo,hi,_ in frames]
    keys=[i+1 for i,(_,_,key) in enumerate(frames) if key]
    stbl=box(b'stbl',full(b'stsd',u(1),desc),
             table(b'stts',[(len(frames),step)]),table(b'ctts',pack_runs((v+shift)*step for v in delta)),
             full(b'stss',u(len(keys)),array(keys)),table(b'stsc',[(1,len(frames),1)]),
             full(b'stsz',u(0),u(len(frames)),array(sizes)),table(b'stco',[(len(ftyp)+16,)]))
    minf=box(b'minf',full(b'vmhd',bytes(8),flags=1),dinf,stbl)
    moov=box(b'moov',mvhd,box(b'trak',tkhd,edit,box(b'mdia',mdhd,hdlr,minf)))
    e.space(target.parent,sum(sizes)+len(moov))
    with target.open('xb') as f:
        f.write(ftyp+u(1)+b'mdat'+struct.pack('>Q',sum(sizes)+16))
        for i,(l,r,_) in enumerate(frames):
            if i%128==0:e.check(stop)
            f.write(u(r-l))
            f.write(d[l:r])
        f.write(moov)

def cut_sample(d,a,edge,n):
    for pos in range(a+16,min(edge-10,a+16384)):
        if d[pos+n] in (1,33,65,101) and d[pos+n+1]>>1 in (0x4d,0x4f,0x44):
            length=avc.integer(d,pos,n)
            if 50<length<2*avc.M and pos+n+length>edge:
                return pos
    return edge

def gaps(d,ix):
    n=ix.prefix
    if not n:return []
    seq=[(l[1],r[0]-n) for l,r in zip(ix.frames,ix.frames[1:])]
    for i,edge in ix.breaks:
        if i and i<=len(seq):
            a,b=seq[i-1]
            seq[i-1]=(a,min(edge,b))
    for j,(a,b) in enumerate(seq):
        if b-a>16384 or any(i==j+1 for i,_ in ix.breaks):
            seq[j]=(a,cut_sample(d,a,b,n))
    start=next((j for j,(a,b) in enumerate(seq) if a!=b),len(seq))
    seq=seq[start:]
    if not seq:return []
    last=ix.frames[-1][1]
    end=min(ix.last,last+16384)
    for pos in range(last+16,end-8):
        if d[pos+n] in (1,33,65,101) and d[pos+n+1]>>1 in (0x4d,0x4f,0x44):
            length=avc.integer(d,pos,n)
            if 50<length<2*avc.M and pos+n+length>ix.last:
                end=pos
                break
    if end-last>20:seq.append((last,end))
    return seq

def packet_starts(data,leaders):
    hits=[0]
    for m in re.finditer(re.escape(data[:1]),data):
        i=m.start()
        if i<8 or i+4>=len(data) or data[i+1] not in leaders:continue
        v=int.from_bytes(data[i-2:i],'big')
        if v and v//(v&-v)&7==7:
            hits.append(i)
    return hits

def predict(d,idx,seq,stop):
    if len(seq)<40:return None
    sample=[d[a:b] for a,b in seq[:1800] if 0<b-a<=16384]
    if len(sample)<40 or len(sample)!=min(1800,len(seq)):return None
    lead,hits=Counter(g[0] for g in sample).most_common(1)[0]
    if lead>>5!=1 or hits<.95*len(sample):return None
    leaders={d[a+1] for a,b in seq if 50<b-a<16384 and d[a]==lead}
    counts=[len(packet_starts(g,leaders)) for g in sample]
    rates=[48000,44100,32000]
    fps=[15,24,25,30,50,60,24000/1001,30000/1001,60000/1001]
    options=[]
    for sr in rates:
        for frequency in fps:
            v=(Fraction(sr,1024)/Fraction(frequency).limit_denominator(1001))
            if not 1<=v<=6:continue
            if abs(sum(counts)/len(counts)-float(v))>.08:continue
            m,n=v.numerator,v.denominator
            # For NTSC rates the period can exceed 20k packets. Sample phase
            # uniformly and refine the best interval instead of rounding the rate.
            for phase in avc.spread(n,64):
                e.check(stop)
                correct=sum(counts[i]==((i+1)*m+phase)//n-(i*m+phase)//n for i in range(len(counts)))
                options.append((correct/len(counts),sr,frequency,m,n,phase))
    if not options or max(options)[0]<.93:return None
    hit,sr,fps,m,n,phase=max(options)
    if n>64:
        def hits_at(ph):
            values=[(i*m+ph)//n for i in range(len(counts)+1)]
            return sum(c==y-x for c,x,y in zip(counts,values,values[1:]))
        phase=max([0,n-1,*range(max(0,phase-n//63),min(n,phase+n//63+1))],key=hits_at)
    return sr,fps,m,n,phase,leaders,hit,lead,tuple(i for i,_ in idx.breaks)

def alternatives(data,count,leaders):
    if data[0]>>5!=1 or not 1<=count<=6:return []
    starts=packet_starts(data,leaders)
    if len(starts)<count:
        starts=packet_starts(data,set(range(256)))
    if not count<=len(starts)<=min(15,count+6):return []
    def chunks(nums):
        return list(zip(nums,nums[1:]+(len(data),)))
    def score(ns):
        return sum((b-a-len(data)/count)**2+(30000 if data[a+1] not in leaders else 0) for a,b in chunks(ns))
    seq=sorted(((0,)+s for s in combinations(starts[1:],count-1)),key=score)
    return [chunks(x) for x in seq[:12] if all(7<=b-a<=8184 for a,b in chunks(x))]

def adts(body,sr):
    n=len(body)+7
    freq={48000:3,44100:4,32000:5}[sr]
    return bytes([255,241,64+4*freq,128+(n>>11),(n>>3)&255,((n&7)<<5)+31,252])+body

def sound(d,seq,model,work,stop,stream,log):
    """Require every ADTS candidate to yield an actual decoded audio frame."""
    sr,fps,m,n,phase,leaders,hit,lead,breaks=model
    target=work/'recovered.aac'
    ceil_rate=(m+n-1)//n
    choices={}
    for attempt in range(5):
        e.check(stop)
        packets={}
        with target.open('wb') as out:
            for i,(a,b) in enumerate(seq):
                if i%100==0:e.check(stop)
                if not 0<b-a<=16384:return None
                raw=d[a:b]
                number=((i+1)*m+phase)//n-(i*m+phase)//n
                if raw[0]!=lead:return None
                if i==0 or i==len(seq)-1 or (breaks and i>=breaks[0]):
                    # At a discontinuity the packet phase is not inherited.
                    number=min(ceil_rate,len(packet_starts(raw,leaders)))
                opts=alternatives(raw,number,leaders)
                if i==len(seq)-1:
                    # An interrupted recording need not end on a complete
                    # interleaving period. Try a shorter end group on decode failure.
                    for count in range(number-1,0,-1):
                        opts+=alternatives(raw,count,leaders)
                pick=choices.get(i,0)
                if pick>=len(opts):
                    log.append(f'Нет проверяемых границ AAC в группе {i+1}.')
                    return None
                for l,h0 in opts[pick]:
                    packets[out.tell()]=i
                    out.write(adts(raw[l:h0],sr))
        def decoded(line):
            if line.isdigit():packets.pop(int(line),None)
        with target.open('rb') as f:
            code=stream([e.PROBE,'-v','quiet','-f','aac','-show_frames','-show_entries','frame=pkt_pos',
                         '-of','csv=p=0',*e.INPUT],stop,f,out=decoded)
        log.append(f'AAC · попытка {attempt+1}, код {code}, неподтверждённых пакетов {len(packets)}.')
        if not code and not packets:
            with target.open('rb') as f:
                code=stream([e.FF,'-v','error','-nostdin','-xerror','-err_detect','explode','-f','aac',*e.INPUT,
                             '-f','null','-'],stop,f)
            if code:return None
            log.append(f'Проверен AAC-LC, стерео. {sr} Гц и {fps:.4g} кадр/с — оценка по периодичности {m}/{n} пакетов. Совпало {hit:.1%} тестовых групп. Повторно проверено групп — {len(choices)}.')
            return target
        if not packets or len(packets)>max(500,len(seq)//20):return None
        for i in set(packets.values()):
            choices[i]=choices.get(i,0)+1
    return None
