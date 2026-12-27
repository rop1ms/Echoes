import sys,time,numpy as np
sys.path.insert(0,sys.argv[1] if len(sys.argv)>1 else str(__import__('pathlib').Path(__file__).resolve().parents[1]/'app'))
import light_dsp as L
from scipy.ndimage import median_filter
from scipy.signal import find_peaks
r=np.random.default_rng(1)
for i in range(300):
    n=int(r.integers(3,900));x=np.round(r.random(n)*r.choice([3,20,1e6]))/7 if i%2 else np.cumsum(r.standard_normal(n))
    s=int(r.choice([3,7,25]));assert np.array_equal(L.median_filter(x,s),median_filter(x,size=s)),(n,s)
    fl=median_filter(x,size=5);h=np.maximum(np.median(x),fl) if i%3 else float(np.median(x))
    kw=dict(height=h,prominence=float(r.random()*2),distance=int(r.integers(1,20)))
    if i%2==0:assert np.array_equal(L.find_peaks(x,**kw)[0],find_peaks(x,**kw)[0]),kw
    kw.pop('distance');assert np.array_equal(L.find_peaks(x,**kw)[0],find_peaks(x,**kw)[0])
M=r.random((2600,64)).astype(np.float32);t=time.time()
for z in((17,1),(1,7)):assert np.array_equal(L.median_filter(M,z,mode='nearest'),median_filter(M,size=z,mode='nearest'))
print('совпадает со SciPy; жанр: %.0f мс'%((time.time()-t)*1000))
