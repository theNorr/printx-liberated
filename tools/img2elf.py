import struct,sys
src,dst=sys.argv[1],sys.argv[2]
d=open(src,'rb').read()
nseg=d[1]; entry=struct.unpack_from('<I',d,4)[0]
off=24; segs=[]
for i in range(nseg):
    addr,ln=struct.unpack_from('<II',d,off); segs.append((addr,d[off+8:off+8+ln])); off+=8+ln
def flags(a):
    if 0x40000000<=a<0x40400000 or 0x400d0000<=a<0x40400000: return 5   # R X
    return 6                                                              # R W
# ELF32 little endian, EM_XTENSA=94
ehsize=52; phsize=32; shsize=40
names=b'\0'+b''.join(f'.seg{i}\0'.encode() for i in range(nseg))+b'.shstrtab\0'
dataoff=ehsize+phsize*nseg
body=b''; offs=[]
for a,s in segs:
    offs.append(dataoff+len(body)); body+=s+b'\0'*((-len(s))%4)
shstroff=dataoff+len(body); body+=names
shoff=dataoff+len(body)+((-len(body))%4); pad=b'\0'*((-len(body))%4)
eh=b'\x7fELF\x01\x01\x01'+b'\0'*9+struct.pack('<HHIIIIIHHHHHH',2,94,1,entry,ehsize,shoff,0x300,ehsize,phsize,nseg,shsize,nseg+2,nseg+1)
ph=b''.join(struct.pack('<IIIIIIII',1,o,a,a,len(s),len(s),flags(a),4) for (a,s),o in zip(segs,offs))
sh=b'\0'*shsize; ni=1
for i,((a,s),o) in enumerate(zip(segs,offs)):
    fl=0x6 if flags(a)==5 else 0x3
    sh+=struct.pack('<IIIIIIIIII',ni,1,fl,a,o,len(s),0,0,4,0); ni+=len(f'.seg{i}')+1
sh+=struct.pack('<IIIIIIIIII',ni,3,0,0,shstroff,len(names),0,0,1,0)
open(dst,'wb').write(eh+ph+body+pad+sh)
for a,s in segs: print(hex(a),len(s))
