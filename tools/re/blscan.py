import struct,sys,os
D=sys.argv[1]
imgs={'program':0x20000,'postboot1':0x920000,'postboot2':0xCC0000,'postboot5':0x1360000}
targets={int(x,16) for x in sys.argv[2].split(',')}
lits={int(x,16) for x in sys.argv[3].split(',')} if len(sys.argv)>3 else set()
for n,base in imgs.items():
    b=open(os.path.join(D,n+'.bin'),'rb').read()
    L=len(b)
    # thumb BL/BLX
    for i in range(0,L-4,2):
        h1,h2=struct.unpack_from('<HH',b,i)
        if (h1>>11)==0b11110 and (h2>>14)==0b11 and ((h2>>12)&1 or not (h2&1)):
            S=(h1>>10)&1; imm10=h1&0x3ff; J1=(h2>>13)&1; J2=(h2>>11)&1; imm11=h2&0x7ff
            I1=1-(J1^S); I2=1-(J2^S)
            imm=(S<<24)|(I1<<23)|(I2<<22)|(imm10<<12)|(imm11<<1)
            if S: imm-=1<<25
            pc=base+i+4
            if (h2>>12)&1: t=pc+imm
            else: t=((pc&~3)+imm)
            if t in targets: print('THUMB-BL',n,hex(base+i),'->',hex(t))
        # thumb B.W (T4) - tail calls and veneer tables (missed before 2026-11-17)
        elif (h1>>11)==0b11110 and (h2>>14)==0b10 and (h2>>12)&1:
            S=(h1>>10)&1; J1=(h2>>13)&1; J2=(h2>>11)&1
            I1=1-(J1^S); I2=1-(J2^S)
            imm=(S<<24)|(I1<<23)|(I2<<22)|((h1&0x3ff)<<12)|((h2&0x7ff)<<1)
            if S: imm-=1<<25
            t=base+i+4+imm
            if t in targets: print('THUMB-B.W',n,hex(base+i),'->',hex(t))
    # ARM BL
    for i in range(0,L-4,4):
        w=struct.unpack_from('<I',b,i)[0]
        if (w>>24)&0xF in (0xB,) or (w>>25)==0x7D:
            off=w&0xffffff
            if off&0x800000: off-=1<<24
            h=((w>>24)&1)<<1 if (w>>25)==0x7D else 0
            t=base+i+8+(off<<2)+h
            if t in targets: print('ARM-BL',n,hex(base+i),'->',hex(t))
    for v in targets|lits:
        for vv in (v,v|1):
            p=struct.pack('<I',vv);j=b.find(p)
            while j>=0:
                print('PTR',n,hex(base+j),'=',hex(vv)); j=b.find(p,j+1)
