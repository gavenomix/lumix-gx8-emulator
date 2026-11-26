import struct,sys,os,re
from capstone import *
D=sys.argv[1]; T=int(sys.argv[2],16); span=int(sys.argv[3],16)
imgs={'program':0x20000,'postboot1':0x920000,'postboot2':0xCC0000,'postboot5':0x1360000}
md=Cs(CS_ARCH_ARM,CS_MODE_THUMB)
for n,base in imgs.items():
    b=open(os.path.join(D,n+'.bin'),'rb').read()
    for i in range(0,len(b)-2,2):
        h=struct.unpack_from('<H',b,i)[0]
        if (h>>11)!=0b01001: continue
        la=((base+i+4)&~3)+(h&0xff)*4-base
        if la+4>len(b): continue
        v=struct.unpack_from('<I',b,la)[0]
        if not (T-span<=v<=T): continue
        rd=(h>>8)&7
        for x in list(md.disasm(b[i:i+48],base+i))[1:14]:
            m=re.match(r'(ldr|str)(b|h|sb|sh)?(\.w)? (\w+), \[r%d(?:, #(0x[0-9a-f]+|\d+))?\]$'%rd, x.mnemonic+' '+x.op_str)
            if m:
                k=int(m.group(5),0) if m.group(5) else 0
                if v+k==T: print(n,hex(x.address),x.mnemonic,x.op_str,'base',hex(v))
            if x.op_str.startswith('r%d,'%rd) and not x.mnemonic.startswith(('str','cmp','tst')): break
