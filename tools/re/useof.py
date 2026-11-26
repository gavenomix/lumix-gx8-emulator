import struct,sys,os
from capstone import *
D=sys.argv[1]; val=int(sys.argv[2],16); off=sys.argv[3]
imgs={'program':0x20000,'postboot1':0x920000,'postboot2':0xCC0000,'postboot5':0x1360000}
md=Cs(CS_ARCH_ARM,CS_MODE_THUMB)
for n,base in imgs.items():
    b=open(os.path.join(D,n+'.bin'),'rb').read()
    p=struct.pack('<I',val); j=b.find(p)
    while j>=0:
        if j%4==0:
            lit=base+j
            # find ldr rX,[pc,#imm] within 1KB before that loads lit
            for i in range(max(0,j-1024),j,2):
                h=struct.unpack_from('<H',b,i)[0]
                if (h>>11)==0b01001:
                    t=((base+i+4)&~3)+(h&0xff)*4
                    if t==lit:
                        rd=(h>>8)&7
                        ins=list(md.disasm(b[i:i+40],base+i))[:10]
                        txt=' | '.join(f'{x.mnemonic} {x.op_str}' for x in ins)
                        if off=='' or off in txt: print(n,hex(base+i),'r%d'%rd,txt[:220])
        j=b.find(p,j+1)
