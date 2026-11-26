import sys,struct,collections
hw=open(sys.argv[1],'rb').read()
emu_all=open(sys.argv[2],'rb').read()
emu=emu_all[0x1C00000:0x1C20000]
print('hw size',len(hw),'all zero?',not any(hw),'all FF?',hw.count(255)==len(hw))
print('hw head',hw[:32].hex()); print('emu head',emu[:32].hex())
ST={0:'ready',1:'done',2:'term',3:'susp',4:'sleep',5:'queue',6:'sem',7:'evflag',8:'blkmem',9:'bytemem',13:'mutex'}
def threads(b,name_from=None):
    out={}
    i=0
    while True:
        i=b.find(b'DRHT',i)
        if i<0: break
        if i%4==0:
            w=struct.unpack_from('<16I',b,i)
            out[0x1C00000+i]=(w[1],w[11],w[12],w[10])
        i+=4
    return out
H=threads(hw); E=threads(emu)
print('threads hw',len(H),'emu',len(E),'same addresses:',set(H)==set(E))
def name(a,np):
    if 0x1C00000<=np<0x1C20000:
        return emu[np-0x1C00000:np-0x1C00000+10].split(b'\0')[0].decode('latin1')
    return emu_all[np:np+10].split(b'\0')[0].decode('latin1') if np<len(emu_all) else '?'
print('hw states',dict(collections.Counter(ST.get(v[2],v[2]) for v in H.values())))
print('emu states',dict(collections.Counter(ST.get(v[2],v[2]) for v in E.values())))
print('ran: hw',sum(1 for v in H.values() if v[0]),'emu',sum(1 for v in E.values() if v[0]))
only_hw=[a for a in H if a in E and H[a][0] and not E[a][0]]
only_emu=[a for a in H if a in E and E[a][0] and not H[a][0]]
print('ran on camera, never in emulator (%d):'%len(only_hw))
for a in sorted(only_hw,key=lambda a:-H[a][0]): print('   %-9s hw runs=%-7d prio=%-3d hw state=%s'%(name(a,E[a][3]),H[a][0],H[a][1],ST.get(H[a][2],H[a][2])))
print('ran in emulator, never on camera (%d):'%len(only_emu),[name(a,E[a][3]) for a in only_emu])
print('prio mismatches:',[(name(a,E[a][3]),H[a][1],E[a][1]) for a in H if a in E and H[a][1]!=E[a][1]][:20])
print('state differs (both ran):')
for a in sorted(H):
    if a in E and H[a][0] and E[a][0] and H[a][2]!=E[a][2]: print('   %-9s hw %s runs=%d | emu %s runs=%d'%(name(a,E[a][3]),ST.get(H[a][2],H[a][2]),H[a][0],ST.get(E[a][2],E[a][2]),E[a][0]))
print('top hw run counts:',[(name(a,E.get(a,(0,0,0,0))[3]),H[a][0]) for a in sorted(H,key=lambda a:-H[a][0])[:25]])
# checklist items inside this range
def w(b,a,n=1): return struct.unpack_from('<%dI'%n,b,a-0x1C00000)
print('timer irq table 0x1C00150 hw :',[x&0xffff for x in w(hw,0x1C00150,12)]); print('                         emu:',[x&0xffff for x in w(emu,0x1C00150,12)])
print('timer ptrs 0x1C000E8 hw :',[hex(x) for x in w(hw,0x1C000E8,12)]); print('                     emu:',[hex(x) for x in w(emu,0x1C000E8,12)])
print('handler irq36 hw',[hex(x) for x in w(hw,0x1C1AA98+8*36,2)],'emu',[hex(x) for x in w(emu,0x1C1AA98+8*36,2)])
dh=sum(1 for i in range(0x140) if w(hw,0x1C1AA98+8*i+4)!=w(emu,0x1C1AA98+8*i+4)); print('handler table entries that differ:',dh)
print('0x1C00374 hw',[hex(x) for x in w(hw,0x1C00374,1)])
same=sum(1 for i in range(0,len(hw),4) if hw[i:i+4]==emu[i:i+4]); print('identical words: %.1f%%'%(100*same/(len(hw)/4)))
