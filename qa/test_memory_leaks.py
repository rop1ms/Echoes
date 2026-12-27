"""Окошки не копятся: после десятков диалогов и меню живых окон и картинок размером с окно не прибавляется."""
import gc,os,sys,unittest
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'app'))
os.environ.setdefault('QT_QPA_PLATFORM','offscreen')
from PyQt6.QtWidgets import QApplication,QInputDialog,QMainWindow,QMenu,QMessageBox,QDialog,QLabel,QVBoxLayout
from PyQt6.QtCore import QEventLoop,QTimer
from PyQt6 import sip
app=QApplication([])
import inapp,ui_anim,ui_reaper
def pump(ms):
    e=QEventLoop();QTimer.singleShot(ms,e.quit);e.exec()
class T(unittest.TestCase):
    @classmethod
    def setUpClass(c):
        c.w=QMainWindow();c.w.resize(1200,800)
        for f in('install',):
            if hasattr(inapp,f):
                try:getattr(inapp,f)(c.w)
                except TypeError:getattr(inapp,f)()
        c.w.show();pump(100)
    def shut(self):QTimer.singleShot(60,lambda:[x.request_close() for x in list(inapp._layers)] or [x.reject() for x in app.topLevelWidgets() if isinstance(x,QDialog) and x.isVisible()])
    def round(self,n):
        for _ in range(n):
            self.shut();QInputDialog.getText(self.w,'Имя','Название');self.shut();QMessageBox.question(self.w,'?','Удалить?')
    def test_dialogs(self):
        self.round(3);pump(3600);gc.collect();a=len(app.allWidgets());self.round(12);pump(3600);gc.collect();b=len(app.allWidgets())
        self.assertLessEqual(b-a,6,f'было {a}, стало {b}')
        full=[o for o in gc.get_objects() if type(o).__name__=='Layer' and not sip.isdeleted(o) and getattr(o,'_backdrop',None) is not None and o not in inapp._layers]
        self.assertEqual(full,[])
    def test_reaper_keeps_used(self):
        kept=QMenu(self.w);loose=QMenu(self.w);ui_reaper.dispose_later(kept,50);ui_reaper.dispose_later(loose,50);ref=sip.unwrapinstance(loose);del loose
        pump(400);self.assertFalse(sip.isdeleted(kept));self.assertNotIn(ref,[sip.unwrapinstance(x) for x in self.w.findChildren(QMenu)])
unittest.main()
