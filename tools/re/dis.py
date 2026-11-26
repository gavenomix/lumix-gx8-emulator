import sys,os,struct
from capstone import *
D=sys.argv[1]
imgs={'program':0x20000,'postboot1':0x920000,'postboot2':0xCC0000,'postboot5':0x1360000}
n=sys.argv[2]; a=int(sys.argv[3],16); e=int(sys.argv[4],16)
base=imgs[n]; b=open(os.path.join(D,n+'.bin'),'rb').read()
md=Cs(CS_ARCH_ARM,CS_MODE_THUMB)
def s(addr):
    o=addr-base
    if 0<=o<len(b):
        z=b[o:o+64].split(b'\0')[0]
        if len(z)>=3 and all(32<=c<127 for c in z): return z.decode()
    return None
for ins in md.disasm(b[a-base:e-base],a):
    extra=''
    if ins.mnemonic.startswith('ldr') and '[pc' in ins.op_str:
        try:
            imm=int(ins.op_str.split('#')[-1].rstrip(']'),16) if '#' in ins.op_str else 0
            la=((ins.address+4)&~3)+imm; v=struct.unpack_from('<I',b,la-base)[0]
            extra=f'  ; ={v:#x} {s(v) or ""}'
        except Exception as ex: pass
    if ins.mnemonic in('adr','add') and 'pc' in ins.op_str: extra='  ;adr'
    print(f'{ins.address:08x}  {ins.mnemonic:8} {ins.op_str}{extra}')
