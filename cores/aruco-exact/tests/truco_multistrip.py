# Contributed by the adversarial review pass: sequential model of OpenCV 5.1 TRUCO *multi-strip*
# findContours (contours_truco.cpp, strips run in order) incl. the boundary-row merge.
"""Sequential simulation of OpenCV 5.1 TRUCO multi-strip findContours (nested parallel_for_ => strips run in order)."""
import sys, os
import numpy as np
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "golden"))
from aexact import contours as G
DX=[1,1,0,-1,-1,-1,0,1]; DY=[0,-1,-1,-1,0,1,1,1]
def trace(img,r,c,rs,ext):
    cx,cy=c,r; sd=-1; s=5 if ext else 1; d=-1; first=True; buf=[]
    if not ext:
        n=0
        for n in range(8):
            i=(s+n)&7
            if img[cy+DY[i],cx+DX[i]]==0: continue
            if cx+DX[i]!=c+1 or cy+DY[i]!=r-1: return None
            break
        else: return None
    while True:
        buf.append((cx-1,cy-1))
        for n in range(8):
            i=(s+n)&7
            if img[cy+DY[i],cx+DX[i]]==0: continue
            d=i; px,py=cx,cy; ny,nx=cy+DY[d],cx+DX[d]
            if ny<rs: return None
            if s<=1 or d<=s-2: img[py,px]=100
            elif img[py,px]==255: img[py,px]=200
            if px==c and py==r and not first and d==sd: return buf
            cx,cy=nx,ny; s=(d+6)&7; break
        if first:
            if d==-1: img[cy,cx]=100; break
            sd=d; first=False
    return buf
def mock(img,r,c,rs):
    cx,cy=c,r; sd=-1; s=5; d=-1; first=True
    while True:
        for n in range(8):
            i=(s+n)&7
            if img[cy+DY[i],cx+DX[i]]==0: continue
            d=i
            if (s<=1 or d<=s-2) and (cx!=c and cy!=r): img[cy,cx]=100
            px,py=cx,cy; cy+=DY[d]; cx+=DX[d]
            if cy<rs: return
            if px==c and py==r and not first and d==sd: return
            s=(d+6)&7; break
        if first:
            if d==-1: break
            sd=d; first=False
def strip(img,rs,re,acc):
    cols=img.shape[1]; il=[]; ef=[]
    for r in range(rs,re+1):
        c=1
        while c<cols-1:
            while c<cols and img[r,c]==0: c+=1
            if c==cols: break
            if img[r,c]==255 and r<re:
                b=trace(img,r,c,rs,True)
                if b is not None:
                    if len(b)>1 and b[-1]==b[0]: b.pop()
                    acc.append(b)
                    if r==rs: ef.append(len(acc)-1)
            elif img[r,c]==255 and r==re:
                mock(img,r,c,rs)
            c+=1
            while c<cols and img[r,c]!=0: c+=1
            if c>=cols: break
            if img[r,c-1]>100 and r>rs:
                b=trace(img,r,c-1,rs,False)
                if b is not None:
                    if len(b)>1 and b[-1]==b[0]: b.pop()
                    acc.append(b)
                    if r==re: il.append(len(acc)-1)
    return il,ef
def truco(binary,nst):
    img=G.pad_state(binary).astype(np.int32); rows=img.shape[0]
    if nst>1:
        rp=(rows-2)//nst; rem=(rows-2)%nst; cur=1; rng=[]
        for t in range(nst):
            e=cur+rp+(1 if t<rem else 0); rng.append((cur,e)); cur=e
    else: rng=[(1,rows-1)]
    accs=[]; ils=[]; efs=[]
    for (a,b) in rng:
        acc=[]; il,ef=strip(img,a,b,acc); accs.append(acc); ils.append(il); efs.append(ef)
    for t in range(len(accs)-1):
        A,B=accs[t],accs[t+1]; kI=len(ils[t]); kE=len(efs[t+1])
        if kI==0 and kE==0: continue
        ts=len(A)-kI; i,j=ts,0; m=[]
        while i<len(A) and j<kE:
            if A[i][0][0]<=B[j][0][0]: m.append(A[i]); i+=1
            else: m.append(B[j]); j+=1
        m+=A[i:]; m+=B[j:kE]
        del A[ts:]; A+=m; del B[:kE]
        ils[t+1]=[x-kE for x in ils[t+1]]; ils[t]=[]; efs[t+1]=[]
    out=[c for acc in accs for c in acc]
    return [np.array(c,np.int32).reshape(-1,2) for c in out[::-1]]
