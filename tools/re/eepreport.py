import json,sys,os,bisect,struct,collections
root=sys.argv[1]; idx=json.load(open(sys.argv[2])); lo=int(sys.argv[3],16); hi=int(sys.argv[4],16)
G=os.path.join(root,'notes','ghidra_out')
funcs=[];f2s=collections.defaultdict(list)
for fn in ('program.bin','pb1_xip.bin','pb2_xip.bin','pb5_xip.bin'):
    for l in open(os.path.join(G,fn+'.functions.txt')):
        p=l.split()
        if p and len(p[0])==8:
            try: funcs.append(int(p[0],16))
            except: pass
    for l in open(os.path.join(G,fn+'.strxref.txt'),encoding='utf-8',errors='replace'):
        p=l.rstrip('\n').split('\t')
        if len(p)>=3:
            for r in p[2].replace('REFS','').split(','):
                r=r.strip()
                if r: f2s[int(r,16)].append(p[1][:40])
funcs.sort()
def fof(a):
    i=bisect.bisect_right(funcs,a)-1
    return funcs[i] if i>=0 else None
U=open(os.path.join(root,'body_backup/parsed/GX8U.bin'),'rb').read()
E=open(os.path.join(root,'decrypted/eep_ow_a.bin'),'rb').read()
for k,v in idx.items():
    off=int(k,16)
    if not(lo<=off<hi): continue
    rs=[x for x in v if x[1]=='R'];ws=[x for x in v if x[1]=='W']
    fs=sorted({fof(int(a,16)) for a,_,_ in v if fof(int(a,16))})
    hints=[]
    for f in fs:
        for s in f2s.get(f,[]):
            if s not in hints: hints.append(s)
    sz=v[0][2]
    bv=U[off] if sz in('b','sb') else struct.unpack_from('<H',U,off&~1)[0]
    ev=E[off] if sz in('b','sb') else struct.unpack_from('<H',E,off&~1)[0]
    mark='*' if bv!=ev else ' '
    print('%s+%04x %-2s body=%-5x tmpl=%-5x R%-2d W%-2d f=%s | %s'%(mark,off,sz,bv,ev,len(rs),len(ws),','.join('%x'%f for f in fs[:4]),' ; '.join(hints[:3])))
