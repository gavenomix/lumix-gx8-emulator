import struct,sys,os
from capstone import *
D=sys.argv[1]; T=int(sys.argv[2],16); want=sys.argv[3]
imgs={'program':0x20000,'postboot1':0x920000,'postboot2':0xCC0000,'postboot5':0x1360000}
md=Cs(CS_ARCH_ARM,CS_MODE_THUMB)
fs=sorted((int(l.split()[0],16),l.split()[1]) for l in open(sys.argv[4]) if l[:2]=='00')
import bisect
for n,base in imgs.items():
    b=open(os.path.join(D,n+'.bin'),'rb').read()
    for i in range(0,len(b)-4,2):
        h1,h2=struct.unpack_from('<HH',b,i)
        if not((h1>>11)==0b11110 and (h2>>14)==0b11 and (h2>>12)&1): continue
        S=(h1>>10)&1; J1=(h2>>13)&1; J2=(h2>>11)&1
        imm=(S<<24)|((1-(J1^S))<<23)|((1-(J2^S))<<22)|((h1&0x3ff)<<12)|((h2&0x7ff)<<1)
        if S: imm-=1<<25
        if base+i+4+imm!=T: continue
        for s0 in range(max(0,i-30),max(0,i-30)+8,2):
            ins=list(md.disasm(b[s0:i],base+s0))
            if ins and ins[-1].address+ins[-1].size==base+i: break
        txt=' | '.join(f'{x.mnemonic} {x.op_str}' for x in ins)
        if want in txt:
            print(n,hex(base+i),txt)
