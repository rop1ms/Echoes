"""Длинная строка у верхнего и нижнего края текста растворяется, а не срезается; фон во время смены песни — без шва."""
import os,sys,unittest
from pathlib import Path
os.environ['QT_QPA_PLATFORM']='offscreen'
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'app'))
import numpy as np
from PyQt6.QtWidgets import QApplication,QWidget
from PyQt6.QtGui import QImage,QColor,QPixmap
from PyQt6.QtCore import Qt,QPoint,QRect
app=QApplication([])
import lyrics_view as L,ph_backdrop as B
def rows(p):
    im=QImage(p.size(),QImage.Format.Format_ARGB32_Premultiplied);im.fill(QColor(0,0,0));p.render(im,QPoint(),flags=QWidget.RenderFlag.DrawChildren)
    b=im.constBits();b.setsize(im.sizeInBytes());return np.frombuffer(b,np.uint8).reshape(im.height(),im.width(),4)[:,:,1].max(1).astype(int)
class T(unittest.TestCase):
    def test_edges(s):
        for liquid,style in((False,{'phantom':True,'fade':.16}),(True,{'fade':0.0,'blur_inactive':False}),(False,{'fade':.22})):
            p=L.LyricsScrollPanel();p.liquid=liquid;p.resize(700,600);p.load([{'ms':i*4000,'text':'ЖШЩ '*40} for i in range(9)],timed=True);p.set_style(style);p.show();app.processEvents();p._timer.stop()
            [c.hide() for c in p.findChildren(QWidget)];p._relayout();p._active_idx=4;p._alpha=[1.0]*9;p._manual_until=float('inf')
            y,h=p._layout[4];n=0;E=min(int(p._font_px()*1.5),100)
            for scroll in(y+h*.3,y+h*.55,y+h*.45-600,y+h*.7-600):
                p._scroll=scroll;r=rows(p)
                for e in(r,r[::-1]):
                    s.assertLessEqual(e[:2].max(),4,(style,e[:6]));x=np.arange(E)/E;s.assertTrue((e[:E]<=255*x*x*(3-2*x)+12).all(),(style,e[:E]));n+=e[:E+40].max()>15
            s.assertGreaterEqual(n,4,style)
    def test_no_seam_while_background_dissolves(s):
        b=B.PhBackground();b.resize(300,200);b._static=QPixmap(300,200);b._static.fill(QColor(200,0,0));f=QPixmap(300,200);f.fill(QColor(0,0,200));b._fade_from=f
        now=[10.0];real=B.time.perf_counter;b._fade_t0=10.0;b._fade_at=0.0
        class C:
            perf_counter=staticmethod(lambda:now[0])
            def __getattr__(s,n):import time;return getattr(time,n)
        old,B.time=B.time,C()
        try:
            g=lambda:b.grab().toImage().pixelColor(5,5).red();a=g();now[0]+=B.FADE_MS/2000;s.assertEqual(g(),a);b._fade_at=b._fade_k();s.assertGreater(g(),a+40)
        finally:B.time=old
unittest.main()
