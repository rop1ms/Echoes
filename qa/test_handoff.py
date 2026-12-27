"""«Продолжить с …?»: что рассказываем, когда предлагаем, что включаем (net_handoff). Без сети и без окна плеера."""
import os,sys,time,types,unittest
from pathlib import Path
from unittest.mock import patch
os.environ['QT_QPA_PLATFORM']='offscreen'
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'app'))
from PyQt6.QtWidgets import QApplication
from PyQt6.QtCore import QObject,Qt
app=QApplication([])
import net_handoff as H,net_devsync as D,ui_anim
NS=types.SimpleNamespace
class Eng:
    def __init__(s):s.current_path='';s.p=0;s.on=False;s.duration=200
    def get_position(s):return s.p
    def is_playing(s):return s.on
    def pause(s):s.on=False
class Win:
    def __init__(s):
        s.engine=Eng();s.library=[{'artist':'A','title':'One','path':'c:/one.mp3'}];s.playlists={'Ночь':{'tracks':[{'artist':'A','title':'One','path':'c:/one.mp3'},{'artist':'B','title':'Two','path':'c:/two.mp3'}]}}
        s.queue_context='library';s.cur=None;s.log=[];s.settings={};s.profile={}
    def _current_track(s):return s.cur
    def _set_playing_ui(s,x):s.log.append(('ui',x))
    def _play_index(s,i,c='library',start_sec=0):s.log.append(('idx',i,c,round(start_sec)))
    def stream_tracks(s,l,start_sec=0):s.log.append(('stream',l[0]['title'],round(start_sec)))
class Net(QObject):
    def __init__(s):
        super().__init__();s.win=Win();s.sent=[];s.cards=[];s.msgs=[]
        s.node=NS(settings={'my_devices':['pc2','tel'],'my_phones':['tel']},store=NS(contact=lambda o:{'name':'Телефон'}),quiz_send='q',call=lambda f,o,m:s.sent.append((o,m)))
        s.notifier=NS(show=lambda k,t,x,p,cb,key=None:(s.cards.append((t,x,cb)),True)[1])
    def running(s):return True
    def _online(s,o):return True
    def toast(s,x):s.msgs.append(x)
NOW={'artist':'B','title':'Two','duration':200,'pos':102,'play':0,'age':5}
class T(unittest.TestCase):
    def setUp(s):
        s.n=Net();s.h=H.get(s.n);s.h.t.stop();s.w=s.n.win
        D.get(s.n).t.stop();D.get(s.n)._got['tel']={'sh':'x','pls':{},'x':{}}
        for o,n,v in((QApplication,'applicationState',staticmethod(lambda:Qt.ApplicationState.ApplicationActive)),(ui_anim,'bring_front',lambda w:None)):
            p=patch.object(o,n,v);p.start();s.addCleanup(p.stop)
    def play(s,t,p,on=True):s.w.cur=t;s.w.engine.current_path=t['path'];s.w.engine.p=p;s.w.engine.on=on
    def test_tell(s):
        s.play(s.w.library[0],0,False);s.h.tick();s.assertEqual(s.n.sent,[])      # после запуска ничего не звучало
        s.w.engine.on=True;s.h.tick();s.assertEqual([o for o,_ in s.n.sent],['pc2','tel']);m=s.n.sent[0][1]
        s.assertEqual((m['t'],m['now']['title'],m['now']['play']),('devsync','One',1));s.assertNotIn('path',m['now'])
        s.w.engine.p=2;s.h.tick();s.assertEqual(len(s.n.sent),2)                  # просто играет — молчим
        s.w.engine.p=90;s.h.tick();s.assertEqual(len(s.n.sent),4)                 # перемотка
        s.w.engine.on=False;s.h.tick();s.assertEqual((s.n.sent[-1][1]['now']['play'],s.n.sent[-1][1]['now']['pos']),(0,90))
        s.h.sent=0;s.h.tick();s.assertEqual(len(s.n.sent),6)
    def test_phone_without_lists_waits(s):
        D.get(s.n)._got.clear();s.play(s.w.library[0],5);s.h.tick();s.assertEqual([o for o,_ in s.n.sent],['pc2'])
    def test_offer_once(s):
        s.h.got('tel',{'now':NOW});s.assertEqual(s.n.cards[0][:2],('Продолжить с 1:42?','B — Two · Телефон'))
        s.h.got('tel',{'now':NOW});s.h.offer();s.assertEqual(len(s.n.cards),1)
        s.h.got('tel',{'now':dict(NOW,pos=150)});s.assertEqual(len(s.n.cards),2)
    def test_no_offer(s):
        for x in({'pos':3},{'pos':195},{'age':90000},{'pos':'nan'},{'pos':None}):
            s.h.got('tel',{'now':dict(NOW,**x)});s.assertEqual(s.n.cards,[],x)
        s.play(s.w.library[0],50);s.h.got('tel',{'now':NOW});s.assertEqual(s.n.cards,[])           # здесь играет
        s.w.engine.on=False;s.h.heard_t=time.time();s.h.got('tel',{'now':dict(NOW,age=60)});s.assertEqual(s.n.cards,[])   # здесь слушали позже
        s.h.got('tel',{'now':['x']});s.h.got('tel',{'now':{}})
    def test_same_place(s):
        s.play({'artist':'B','title':'Two','path':'c:/two.mp3'},100,False);s.h.got('tel',{'now':NOW});s.assertEqual(s.n.cards,[])
    def test_take(s):
        s.h.got('tel',{'now':dict(NOW,play=1,pl='Ночь')});s.n.cards[0][2]();s.assertEqual(s.w.log,[('idx',1,'Ночь',102)])
        s.assertEqual(s.n.sent[-1],('tel',{'t':'devsync','pls':{},'take':1}))
        s.w.log.clear();s.h.got('tel',{'now':dict(NOW,artist='A',title='One')});s.h.take('tel');s.assertEqual(s.w.log,[('idx',0,'library',102)])
        s.w.log.clear();s.h.got('tel',{'now':dict(NOW,artist='X',title='Net')});s.h.take('tel');s.assertEqual(s.w.log,[('stream','Net',102)])
    def test_taken(s):
        s.play(s.w.library[0],50);s.h.got('tel',{'take':1});s.assertFalse(s.w.engine.on);s.assertIn('Телефон',s.n.msgs[0])
    def test_silent_remote_stops_counting(s):
        r=H.Remote(dict(NOW),dict(NOW,play=1),1000);s.assertEqual(r.pos(1030),132);s.assertEqual(r.pos(9000),177);s.assertFalse(r.plays(9000));s.assertGreater(r.heard(9000),7000)
unittest.main()
