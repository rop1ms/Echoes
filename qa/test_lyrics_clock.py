"""Заливка слов идёт ровно: дрожь часов, одиночный скачок на 0,3 с, пауза, замедление, перемотка."""
import os,sys,types,unittest
from pathlib import Path
os.environ['QT_QPA_PLATFORM']='offscreen'
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'app'))
from PyQt6.QtWidgets import QApplication
app=QApplication([])
import lyrics_view as L,audio_engine as A,vlc
class Clk:
    t=100.
    def perf_counter(s):return s.t
    def monotonic(s):return s.t
    def __getattr__(s,n):import time;return getattr(time,n)
C=Clk();L.time=C;A.time=C
def panel():
    p=L.LyricsScrollPanel();p.load([{'ms':i*2000,'text':f'раз два три {i}'} for i in range(30)],timed=True);return p
def play(p,real,sec,rate=1.,feed=.1):
    out=[];n=0;start=C.t
    while C.t-start<sec:
        if C.t-start>=n*feed-1e-9:p.set_pos_ms(real(C.t-start),rate);n+=1
        out.append(p._now_ms());C.t+=1/60
    return out
class T(unittest.TestCase):
    def steady(s,o,rate=1.,tol=6):
        d=[b-a for a,b in zip(o,o[1:])];s.assertGreaterEqual(min(d),0);s.assertLess(max(d),1000/60*rate+tol)
    def test_jitter(s):
        import random;r=random.Random(1);o=play(panel(),lambda t:5000+t*1000+r.uniform(-25,25),6);s.steady(o[1:]);s.assertAlmostEqual(o[-1],10980,delta=40)
    def test_slowed_and_fast(s):
        for k in(.8,1.3):o=play(panel(),lambda t:5000+t*1000*k,5,k);s.steady(o,k,2);s.assertAlmostEqual(o[-1],5000+4983*k,delta=20)
    def test_seek_is_immediate(s):
        for to in(30000,1000):p=panel();play(p,lambda t:12000+t*1000,1);s.assertAlmostEqual(play(p,lambda t:to+t*1000,.05)[0],to,delta=2)
    def test_pause_does_not_run_or_jump(s):
        p=panel();a=play(p,lambda t:5000+t*1000,1)[-1];p.hold();C.t+=.3;s.assertLessEqual(p._now_ms()-a,20);b=p._now_ms();C.t+=5;p.hold();s.assertEqual(p._now_ms(),b)
        o=play(p,lambda t:6000+t*1000,1);s.assertGreaterEqual(min(o),b-20);s.steady(o[1:])
    def test_refined_words_keep_current_line(s):
        p=panel();play(p,lambda t:5000+t*1000,.2);p._update_state();a=p._active_idx;old=p._est[a];new=[[(1,'x',2)]]*30;p.set_word_timings(p._src_lines,new);s.assertEqual(p._est[a],old);s.assertEqual(p._est[a+1],new[0])
    def test_engine_glitch(s):
        P=types.SimpleNamespace(get_state=lambda:vlc.State.Playing);e=types.SimpleNamespace(player=P,speed=1.,current_path='a');f=lambda x:A.AudioEngine._steady(e,x)
        x=10.;f(x)
        for i in range(200):
            C.t+=.02;x+=.02;got=f(x+(.29 if i%17==5 else 0));s.assertAlmostEqual(got,x,delta=.001)
        x+=.3;r=[]                                             # настоящий сдвиг принимается быстро
        for i in range(12):C.t+=.02;x+=.02;r.append(f(x))
        s.assertAlmostEqual(r[-1],x,delta=.001);C.t+=.02;s.assertEqual(f(50.),50.)
unittest.main()
