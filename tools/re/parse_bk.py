import struct,sys,os,re
root=sys.argv[1]
out=os.path.join(root,'body_backup','parsed'); os.makedirs(out,exist_ok=True)
def parse(fn):
    words=[]
    for line in open(fn,'rb').read().decode('ascii').split('\r\n'):
        if line.startswith('H'):
            toks=line[5:].strip().strip(',').split(',')
            words+= [int(t,16) for t in toks if t]
    return b''.join(struct.pack('<H',w) for w in words)
res={}
for nm,ref in (('GX8U','eep_ow_a.bin'),('GX8F','eep_adjfix.bin')):
    b=parse(os.path.join(root,'body_backup',nm+'.TXT'))
    open(os.path.join(out,nm+'.bin'),'wb').write(b)
    r=open(os.path.join(root,'decrypted',ref),'rb').read()
    diff=sum(1 for i in range(min(len(b),len(r))) if b[i]!=r[i])
    print(nm,'parsed',hex(len(b)),'| vs',ref,hex(len(r)),'differing bytes:',diff)
    res[nm]=b
F=res['GX8F'];U=res['GX8U']
h=lambda d,o: struct.unpack_from('<H',d,o)[0]
print('F+0x1E=%04x  F+0x1C=%04x  F+0x21A=%04x  F+0x21E=%04x  F+0x38C=%04x'%(h(F,0x1e),h(F,0x1c),h(F,0x21a),h(F,0x21e),h(F,0x38c)))
print('U+0x330=%04x U+0x31C=%04x U+0x308=%04x U+0x32E=%04x U+0x7D=%02x U+0x1FF6=%04x'%(h(U,0x330),h(U,0x31c),h(U,0x308),h(U,0x32e),U[0x7d],h(U,0x1ff6)))
p=open(os.path.join(root,'decrypted','program.bin'),'rb').read();B=0x20000
ok=True;i=0
while True:
    idx=h(p,0x600588-B+2*i); exp=h(p,0x6005b2-B+2*i)
    if idx*2+2<=len(U) and h(U,idx*2)!=exp: ok=False;print('marker mismatch idx',hex(idx))
    if idx==0xfff: break
    i+=1
print('U marker check (0x33DDAC logic):','PASS' if ok else 'FAIL',i+1,'markers')
