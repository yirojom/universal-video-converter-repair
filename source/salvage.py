"""Read-only ISO BMFF inspection and extraction of self-describing payloads."""
from dataclasses import dataclass,field
from mmap import mmap,ACCESS_READ
from pathlib import Path
import re
import engine as e
import avc

MIB=1024**2
WINDOW=2*MIB
START=b'\0\0\0\1'
TYPES={'h264':(7,8),'hevc':(32,33,34)}
PREFIX=re.compile(rb'\x00[\x00-\x7f]..(?:[\x67\x68\x27\x28\x47\x48]|[\x01\x21\x41\x61\x25\x45\x65][\x80-\xff]|[\x40\x42\x44]\x01|[\x00\x02\x26\x28\x2a]\x01[\x80-\xff])',re.S)
STARTCODE=re.compile(rb'\x00\x00\x00?\x01')
MAGIC=re.compile(rb'mvhd|avcC|hvcC|mdat|moov|moof')
CHILDREN={b'mvhd',b'trak',b'udta',b'uuid',b'mvex',b'meta',b'free',b'iods',b'ctab',b'clip',b'cmov',b'wide',b'pssh'}

def num(buf,pos,n=4):
    return int.from_bytes(buf[pos:pos+n],'big')

def be(n):
    return n.to_bytes(4,'big')


@dataclass
class Evidence:
    spans:list=field(default_factory=list)
    changes:dict=field(default_factory=dict)
    params:dict=field(default_factory=lambda:{'h264':{},'hevc':{}})
    hints:set=field(default_factory=set)
    lengths:dict=field(default_factory=dict)
    saw_picture:bool=False
    samples:int=0
    codec:str=''
    is_mp4:bool=False
    fragmented:bool=False
    tables:int=0
    tracks:dict=field(default_factory=dict)
    index:object=None
    examined:bool=False
    fragment_samples:list=field(default_factory=list)

    @property
    def reference_possible(self):
        # A filename, a box named "mdat", or damaged bytes alone are insufficient.
        return bool(self.is_mp4 and self.spans and self.codec in TYPES and
                    self.saw_picture and self.samples and not self.tracks.get('raw')
                    and not all(k in self.params[self.codec] for k in TYPES[self.codec]))

    def describe(self):
        messages=[]
        if self.spans:
            messages.append(f'Блоков данных — {len(self.spans)}. Доступно байт — {sum(y-x for x,y in self.spans)}.')
        if self.fragmented:
            messages.append(f'Фрагментированный MP4. Проверены границы {len(self.fragment_samples)} выборок trun.')
        if self.tables:messages.append(f'Восстановлены счётчики таблиц — {self.tables}.')
        if self.codec:
            messages.append('Признаки кодека '+self.codec.upper()+'.')
        if self.codec in TYPES:
            complete=all(i in self.params[self.codec] for i in TYPES[self.codec])
            messages.append('Найдены параметры декодера внутри записи.' if complete else
                            'В исследованных блоках не найден полный набор параметров декодера.')
        if self.changes:
            messages.append('Найдены границы повреждённых блоков. Возможна пересборка на копии.')
        return messages


def box(data,start):
    if start<0 or start+8>len(data):
        return 0,b'',0
    n=num(data,start)
    hdr=16 if n==1 else 8
    if n==1:
        n=num(data,start+8,8)
    elif not n:
        n=len(data)-start
    return n,data[start+4:start+8],hdr


def movie_end(data,start):
    """Infer a moov boundary only from a contiguous movie header and track boxes."""
    pos=start+8
    track=False
    for _ in range(4096):
        n,kind,head=box(data,pos)
        if kind not in CHILDREN or n<head or pos+n>len(data):
            break
        if kind==b'trak':
            track=True
        pos+=n
    return pos if track else 0


def parse_config(data,at,result):
    n=num(data,at-4)
    if n<15 or n>MIB or at-4+n>len(data):
        return
    body=data[at+4:at-4+n]
    if not body or body[0]!=1:
        return
    codec='h264' if data[at:at+4]==b'avcC' else 'hevc'
    found={}
    try:
        if codec=='h264':
            length=(body[4]&3)+1
            pos=6
            groups=2
        else:
            length=(body[21]&3)+1
            pos=23
            groups=body[22]
        for j in range(groups):
            if codec=='h264':
                if j==0:
                    count=body[5]&31
                else:
                    count=body[pos]
                    pos+=1
            else:
                count=num(body,pos+1,2)
                pos+=3
            if count>256:
                return
            for _ in range(count):
                size=num(body,pos,2)
                pos+=2
                if size<2 or pos+size>len(body):
                    return
                raw=body[pos:pos+size]
                kind=raw[0]&31 if codec=='h264' else (raw[0]>>1)&63
                if kind in TYPES[codec]:
                    found[kind]=raw
                pos+=size
    except IndexError:
        return
    if codec=='h264' and len(found)==2:
        try:
            avc.config(found[7],found[8])
            avc.check(body[4]&252==252 and body[5]&224==224 and body[1:4]==found[7][1:4])
        except avc.Bad:return
    if len(found)==len(TYPES[codec]):
        result.params[codec].update(found)
        result.lengths[codec]=length
        result.hints.add(codec)


def children(data,start,end):
    for _ in range(60000):
        if start+8>end:return
        n,k,h=box(data,start)
        if n<h or n+start>end:return
        yield k,start+h,start+n
        start+=n

def table_counts(data,start,end,r):
    # Recover only a missing count from an intact, fixed-width table box.
    for kind,a,b in children(data,start,end):
        if kind in (b'trak',b'mdia',b'minf',b'stbl'):
            if kind==b'stbl':
                for t,u,v in children(data,a,b):
                    size={b'stsz':4,b'stco':4,b'co64':8,b'stts':8,b'ctts':8,b'stss':4,b'stsc':12}.get(t)
                    if not size or v-u<8:continue
                    if t==b'stsz' and num(data,u+4):continue
                    count=u+(8 if t==b'stsz' else 4)
                    span=v-count-4
                    if span>0 and not span%size and 0<span//size<=2_000_000 and num(data,count)!=span//size:
                        r.changes[count]=be(span//size)
                        r.tables+=1
            else:
                collect_track(data,a,b,r,kind)

def collect_track(data,start,end,r,parent):
    # Bounded recursion on known parent-child pairs.
    expected={b'trak':b'mdia',b'mdia':b'minf'}
    if parent==b'minf':
        for k,a,b in children(data,start,end):
            if k==b'stbl':table_counts(data,a-8,b,r)
    else:
        for k,a,b in children(data,start,end):
            if k==expected[parent]:collect_track(data,a,b,r,k)

def fragment(data,moof,start,end,r):
    # Use explicit base offsets or default-base-is-moof. Never guess offsets
    # across tracks or protected samples. A truncated run contributes its prefix.
    for k,a,b in children(data,start,end):
        if k!=b'traf':continue
        base=None
        default=0
        for tag,u,v in children(data,a,b):
            if v-u<8:continue
            flags=num(data,u)&0xffffff
            if tag==b'tfhd':
                base=num(data,u+8,8) if flags&1 else moof if flags&0x20000 else None
                pos=u+8+8*bool(flags&1)+4*bool(flags&2)+4*bool(flags&8)
                if flags&16 and pos+4<=v:default=num(data,pos)
            if tag!=b'trun' or base is None or not flags&1 or v-u<12:continue
            n=num(data,u+4)
            off=base+int.from_bytes(data[u+8:u+12],'big',signed=True)
            row=u+12+4*bool(flags&4)
            width=4*sum(bool(flags&bit) for bit in (256,512,1024,2048))
            if row+width*n!=v or n>250000-len(r.fragment_samples):continue
            for i in range(n):
                size=num(data,row+i*width+4*bool(flags&256)) if flags&512 else default
                if size<=0 or off<end or off+size>len(data):break
                r.fragment_samples.append((off,off+size))
                off+=size

def inspect(path,stop):
    r=Evidence()
    with path.open('rb') as f, mmap(f.fileno(),0,access=ACCESS_READ) as data:
        size=len(data)
        head=data[:4096]
        r.is_mp4=head[4:8] in (b'ftyp',b'mdat',b'moov',b'styp',b'moof',b'wide',b'free')
        if b'x264 - core' in head or b'avc1' in head[:44]:
            r.hints.add('h264')
        if b'x265' in head or b'hvc1' in head[:44]:
            r.hints.add('hevc')
        # First use the actual top-level structure, including extended and open-ended boxes.
        at=0
        for i in range(200000):
            if i%1024==0:
                e.check(stop)
            n,kind,hlen=box(data,at)
            if not hlen:
                break
            if kind==b'mdat' and at+hlen<size:
                r.is_mp4=True
                if n>hlen:
                    r.spans.append((at+hlen,min(size,at+n)))
                if n>size-at and size-at<=0xffffffff and hlen==8:
                    r.changes[at]=be(size-at)
            if kind==b'moof':
                r.fragmented=True
                if at+n<=size:fragment(data,at,at+hlen,at+n,r)
            if kind==b'moov' and at+n<=size:
                table_counts(data,at+hlen,at+n,r)
            if n<hlen or n+at>size:
                break
            at+=n
        # Find intact children even when an earlier damaged box masks the tail.
        hits=0
        for start in range(0,size,WINDOW):
            e.check(stop)
            for match in MAGIC.finditer(data,start,min(size,start+WINDOW+3)):
                pos=match.start()
                if pos<4 or pos>=start+WINDOW:
                    continue
                kind=match.group()
                hits+=1
                if hits>200000:
                    break
                if kind in (b'avcC',b'hvcC'):
                    parse_config(data,pos,r)
                elif kind==b'mvhd' and pos>=12 and 96<=num(data,pos-4)<=256:
                    moov=pos-12
                    end=movie_end(data,moov)
                    if end and end-moov<=0xffffffff:
                        r.is_mp4=True
                        if data[moov+4:moov+8]!=b'moov':
                            r.changes[moov+4]=b'moov'
                        if num(data,moov)!=end-moov and (num(data,moov)<16 or moov+num(data,moov)>size):
                            r.changes[moov]=be(end-moov)
                        for lo,hi in r.spans:
                            if lo<moov<hi and data[lo-4:lo]==b'mdat' and moov-lo<0xfffffff0:
                                r.changes[lo-8]=be(moov-lo+8)
                elif kind==b'mdat' and not r.spans and pos+4<size:
                    n,_,hdr=box(data,pos-4)
                    if r.is_mp4 or (pos<4096 and n>=hdr+4 and n<=size-pos+4):
                        lo=pos-4+hdr
                        hi=min(size,pos-4+n) if n>hdr else size
                        if hi>lo:
                            r.spans.append((lo,hi))
                            r.is_mp4=True
            if hits>200000:
                break
        if not r.spans and size>24 and (not r.is_mp4 or not r.changes):
            # Also recognize standalone elementary streams, without inferring an MP4 from the extension.
            r.spans=[(0,size)]
            r.tracks['raw']=True
        if r.fragment_samples:
            from bisect import bisect_right
            def inside(pair):
                i=bisect_right(r.spans,(pair[0],size+1))-1
                return i>=0 and r.spans[i][1]>=pair[1]
            r.fragment_samples=[item for item in r.fragment_samples if inside(item)]
        if len(r.hints)==1:
            r.codec=next(iter(r.hints))
    return r


def kind_of(codec,first):
    return first&31 if codec=='h264' else (first>>1)&63

def nal_info(data,lo,hi,codec):
    if hi-lo<3 or hi-lo>16*MIB or data[lo]&128:
        return None
    kind=kind_of(codec,data[lo])
    if codec=='hevc' and data[lo+1]!=1:
        return None
    if kind in TYPES[codec]:
        if hi-lo>1024 or (kind in (7,33) and hi-lo<8):
            return None
        if codec=='h264' and kind==7 and data[lo+1] not in (44,66,77,83,86,88,100,110,118,122,128,134,135,138,139,144,244):
            return None
        role='param'
    elif codec=='h264' and kind in (1,5):
        if hi-lo<5 or not data[lo+1]&128:
            return None
        role='key' if kind==5 else 'frame'
    elif codec=='hevc' and kind in (0,1,16,17,18,19,20,21):
        if hi-lo<6 or not data[lo+2]&128:
            return None
        role='key' if kind>=16 else 'frame'
    else:
        return None
    if data.find(b'\x00\x00\x01',lo,hi)!=-1 or data.find(b'\x00\x00\x00',lo,hi)!=-1:
        return None
    return role,kind


def candidates(data,lo,hi,stop,codec,length):
    """Recognize independent NALs across interleaved audio and video chunks."""
    search=PREFIX if length==4 else re.compile(rb'[\x67\x68\x41\x65\x01\x21\x61\x40\x42\x44\x02\x26\x28]')
    pos=lo
    while pos<hi:
        e.check(stop)
        end=min(hi,pos+WINDOW)
        while pos<end:
            hit=search.search(data,pos if length==4 else pos+length,min(hi,end+8))
            if not hit:
                pos=end
                break
            at=hit.start() if length==4 else hit.start()-length
            size=num(data,at,length)
            u=at+length
            v=u+size
            pos=at+1
            if v>hi or size<3:
                continue
            info=nal_info(data,u,v,codec)
            if info:
                yield (*info,u,v)
                pos=v
                e.check(stop)


def annex_units(data,lo,hi,stop,codec):
    cur=None
    for start in range(lo,hi,WINDOW):
        e.check(stop)
        for hit in STARTCODE.finditer(data,start,min(hi,start+WINDOW+3)):
            if hit.start()>=start+WINDOW or (cur is not None and hit.start()<cur):
                continue
            if cur is not None:
                info=nal_info(data,cur,hit.start(),codec)
                if info:
                    yield (*info,cur,hit.start())
            cur=hit.end()
    if cur is not None:
        info=nal_info(data,cur,hi,codec)
        if info:
            yield (*info,cur,hi)


def extract_nals(path,work,stop,r,codec,annex=False,probe_only=False):
    params=dict(r.params[codec])
    target=work/(('probe' if probe_only else 'elementary')+str(int(annex))+'.'+codec)
    started=False
    count=0
    keys=0
    length=r.lengths.get(codec,4)
    if codec=='h264' and r.index:
        ix=r.index
        if not ix.frames or annex!=(ix.prefix==0) or not all(i in params for i in (7,8)):return None
        try:avc.config(params[7],params[8])
        except avc.Bad:return None
        import deep
        with path.open('rb') as f,mmap(f.fileno(),0,access=ACCESS_READ) as data:
            deep.write_raw(data,ix.frames[:16] if probe_only else ix.frames,(params[7],params[8]),target,stop)
        return target
    with path.open('rb') as f, mmap(f.fileno(),0,access=ACCESS_READ) as data,target.open('xb') as dest:
        for lo,hi in r.spans:
            units=(annex_units(data,lo,hi,stop,codec) if annex else candidates(data,lo,hi,stop,codec,length))
            for role,kind,u,v in units:
                e.check(stop)
                if role=='param':
                    params[kind]=data[u:v]
                    continue
                if role=='key':
                    keys+=1
                    started=True
                if not started:
                    continue
                count+=1
                if any(k not in params for k in TYPES[codec]):
                    continue
                if count%64==1 or v-u>MIB:
                    e.space(work,v-u)
                if role=='key':
                    for k in TYPES[codec]:
                        dest.write(START+params[k])
                dest.write(START)
                dest.write(data[u:v])
                if probe_only and count>=16:
                    return target
    if keys and (count>=2 or codec in r.hints or target.stat().st_size):
        r.saw_picture=True
        if count>r.samples or not r.codec:
            r.codec=codec
            r.samples=count
        r.params[codec].update(params)
    if target.stat().st_size:
        return target
    target.unlink()
    return None


def audio_header(buf,pos):
    if len(buf)<pos+7 or buf[pos]!=255:
        return None
    b,c,d=buf[pos+1:pos+4]
    if b&0xf6==0xf0 and ((c>>2)&15)<13:  # ADTS with or without CRC
        n=((d&3)<<11)+(buf[pos+4]<<3)+(buf[pos+5]>>5)
        if 7<n<=8191:
            return 'aac',n,c
    if b&0xfe==0xfa and ((c>>2)&3)<3:  # MPEG-1 layer III
        rate=(44100,48000,32000)[(c>>2)&3]
        kbps=(0,32,40,48,56,64,80,96,112,128,160,192,224,256,320,0)[c>>4]
        if kbps:
            return 'mp3',144000*kbps//rate+((c>>1)&1),rate
    return None


def extra_tracks(path,work,stop,r):
    """Recover JPEG images and independently framed audio. Never guess raw AAC parameters."""
    tracks={}
    audio=None
    jpeg=None
    try:
        with path.open('rb') as f,mmap(f.fileno(),0,access=ACCESS_READ) as data:
            for lo,hi in r.spans:
                pos=lo
                while pos<hi:
                    e.check(stop)
                    edge=min(hi,pos+WINDOW)
                    at=data.find(b'\xff\xd8\xff',pos,min(edge+2,hi))
                    if at<0:
                        pos=edge
                        continue
                    end=data.find(b'\xff\xd9',at+3,min(hi,at+32*MIB))
                    pos=at+3
                    if end<0:
                        pos=min(hi,at+32*MIB)
                        continue
                    if end<at+64 or data.find(b'\xff\xda',at,end)<0:
                        continue
                    if not jpeg:
                        tracks['mjpeg']=work/'frames.mjpg'
                        jpeg=tracks['mjpeg'].open('xb')
                    e.space(work,end+2-at)
                    jpeg.write(data[at:end+2])
                    pos=end+2
                pos=lo
                while pos<hi:
                    e.check(stop)
                    edge=min(hi,pos+WINDOW)
                    at=data.find(b'\xff',pos,edge)
                    if at<0:
                        pos=edge
                        continue
                    pos=at+1
                    h=audio_header(data,at)
                    if not h or (audio and h[0] not in tracks):
                        continue
                    last=at
                    frames=0
                    while last<hi:
                        item=audio_header(data,last)
                        if not item or item[::2]!=h[::2] or last+item[1]>hi:
                            break
                        last+=item[1]
                        frames+=1
                        if last-at>=WINDOW:
                            break
                    if frames<4:
                        continue
                    if not audio:
                        tracks[h[0]]=work/('sound.'+h[0])
                        audio=tracks[h[0]].open('xb')
                    e.space(work,last-at)
                    audio.write(data[at:last])
                    pos=last
    finally:
        if jpeg:
            jpeg.close()
        if audio:
            audio.close()
    return tracks


def identify(data_path,r,stop):
    """Inspect elementary headers in place, including in-band parameter sets, without creating files."""
    if r.examined:return
    r.examined=True
    with data_path.open('rb') as f,mmap(f.fileno(),0,access=ACCESS_READ) as data:
        if not r.is_mp4 and not STARTCODE.search(data[:4096]) and not r.hints:return
        if r.codec!='h264':
            budget=16*MIB
            for lo,hi in r.spans:
                hi=min(hi,lo+budget)
                if lo>=hi:break
                budget-=hi-lo
                for units in (candidates(data,lo,hi,stop,'hevc',r.lengths.get('hevc',4)),
                              annex_units(data,lo,hi,stop,'hevc')):
                    for role,kind,start,end in units:
                        if role=='param':r.params['hevc'][kind]=data[start:end]
                        if role=='key' and (len(r.params['hevc'])==3 or r.codec=='hevc'):
                            r.codec='hevc'
                            return
    if r.codec not in ('','h264'):return
    if r.params['h264'] and r.codec=='h264' and not r.changes and not r.spans:return
    r.index=avc.scan(data_path,r,stop,lambda *_:None)
    if r.index.frames:
        r.codec='h264'
        r.saw_picture=True
        r.samples=len(r.index.frames)
        r.params['h264']=r.index.headers.copy()
        r.lengths['h264']=r.index.prefix
    elif not r.params['h264']:
        r.codec=''
