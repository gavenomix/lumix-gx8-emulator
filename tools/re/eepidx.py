import struct,sys,os,re,bisect,collections,json
from capstone import *
D=sys.argv[1]; BASE=int(sys.argv[2],16); SIZE=int(sys.argv[3],16); out=sys.argv[4]
imgs={'program':0x20000,'postboot1':0x920000,'postboot2':0xCC0000,'postboot5':0x1360000}
md=Cs(CS_ARCH_ARM,CS_MODE_THUMB)
acc=collections.defaultdict(set)
pat=re.compile(r'^(ldr|str)(b|h|sb|sh|d)?(\.w)? (\w+)(?:, (\w+))?, \[(\w+)(?:, #(-?0x[0-9a-f]+|-?\d+))?\]')
for n,base in imgs.items():
    b=open(os.path.join(D,n+'.bin'),'rb').read()
    for i in range(0,len(b)-2,2):
        h=struct.unpack_from('<H',b,i)[0]
        rd=None
        if (h>>11)==0b01001:
            la=((base+i+4)&~3)+(h&0xff)*4-base; rd='r%d'%((h>>8)&7); L=2
        else:
            # ldr.w rX,[pc,#imm] : f8df xxxx
            if h==0xf8df and i+4<=len(b):
                h2=struct.unpack_from('<H',b,i+2)[0]
                la=((base+i+4)&~3)+(h2&0xfff)-base; rd=['r0','r1','r2','r3','r4','r5','r6','r7','r8','sb','sl','fp','ip','sp','lr','pc'][h2>>12]; L=4
            else: continue
        if la<0 or la+4>len(b): continue
        v=struct.unpack_from('<I',b,la)[0]
        if not (BASE<=v<BASE+SIZE): continue
        delta=v-BASE
        for x in list(md.disasm(b[i+L:i+L+64],base+i+L))[:16]:
            s=x.mnemonic+' '+x.op_str
            m=pat.match(s)
            if m and m.group(6)==rd:
                k=int(m.group(7),0) if m.group(7) else 0
                off=delta+k
                if 0<=off<SIZE: acc[off].add((x.address,'W' if m.group(1)=='str' else 'R',(m.group(2) or 'w')))
            ops=x.op_str.split(', ')
            if ops and ops[0]==rd and not x.mnemonic.startswith(('str','cmp','tst','cbz','cbnz')): break
            if x.mnemonic in ('bl','blx','b','bx','pop') or x.mnemonic.startswith('pop'): break
json.dump({hex(k):sorted([(hex(a),rw,sz) for a,rw,sz in v]) for k,v in sorted(acc.items())},open(out,'w'))
print('offsets with accesses:',len(acc))
