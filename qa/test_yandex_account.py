"""Вход в Яндекс Музыку на поддельном сервере: ключ зашифрован и никуда лишнему не уходит, лайки, закрытые плейлисты, устаревший вход, перенос и обновление."""
import os,sys,tempfile,time,unittest,types
from pathlib import Path
os.environ['QT_QPA_PLATFORM']='offscreen'
ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT/'app'))
import data_home
D=Path(tempfile.mkdtemp());data_home.root=lambda:D
import requests
from PyQt6.QtWidgets import QApplication,QWidget,QVBoxLayout,QMessageBox
from PyQt6.QtGui import QIcon
app=QApplication([])
import yandex_account as A,yandex_ui as U,playlist_sync as P
TOK='y0_FAKEfake-TOKEN_123456';log=[];alive=[True]
def tr(i):return {'id':str(i),'title':f'T{i}','artists':[{'name':'X'}],'durationMs':200000,'coverUri':'avatars.yandex.net/get-music/1/%%','albums':[{'title':'Alb'}]}
class R:
    def __init__(s,c,d):s.status_code=c;s.d=d
    def json(s):return {'result':s.d}
def req(m,url,data=None,timeout=None,allow_redirects=True,headers=None):
    log.append((m,url,headers));assert url.startswith('https://api.music.yandex.net/') and allow_redirects is False
    if not alive[0] or headers['Authorization']!='OAuth '+TOK:return R(401,None)
    p=url.split('.net',1)[1]
    if p=='/account/status':return R(200,{'account':{'uid':77,'login':'ivan','displayName':'Иван'},'plus':{'hasPlus':True}})
    if p=='/users/77/likes/tracks':return R(200,{'library':{'tracks':[{'id':str(i),'albumId':'9'} for i in range(600)]}})
    if p=='/users/77/playlists/list':return R(200,[{'kind':3,'title':'Мне нравится','trackCount':600},{'kind':1003,'title':'Секрет','trackCount':2,'visibility':'private'}])
    if p=='/tracks':return R(200,[tr(x.split(':')[0]) for x in data['track-ids'].split(',')])
    if p.startswith('/users/77/playlists/1003'):return R(200,{'title':'Секрет','trackCount':2,'tracks':[{'id':1,'track':tr(1)},{'id':2,'albumId':5}]})
    return R(404,None)
requests.request=req
def spin(f,s=6):
    t=time.time()
    while not f() and time.time()-t<s:app.processEvents();time.sleep(.01)
class Win(QWidget):
    def __init__(s):super().__init__();s.t=[];s.settings={};s.library=[];s.playlists={};s.queue_context='';s._ya=None
    def _toast(s,x):s.t.append(x)
    def __getattr__(s,n):
        if n in('_ya_save_playlists','_refresh_playlists','_notify_tracks_changed','_collab_changed'):return lambda *a:None
        raise AttributeError(n)
class T(unittest.TestCase):
    def setUp(s):alive[0]=True;A._save(None);log.clear()
    def enter(s):return A._adopt(f'access_token={TOK}&token_type=bearer&expires_in=31536000')
    def test_key_is_encrypted_and_survives(s):
        i=s.enter();s.assertEqual((i['name'],i['plus'],i['stale']),('Иван',True,False));s.assertNotIn('token',i)
        raw=A.FILE.read_bytes();s.assertNotIn(TOK.encode(),raw);s.assertNotIn(b'ivan',raw);A._mem.update(read=False,d=None);s.assertEqual(A.info()['login'],'ivan')
        import ya_backup;s.assertIn(A.FILE.name,ya_backup.SKIP_FILES);A.logout();s.assertFalse(A.FILE.exists());s.assertIsNone(A.info())
    def test_bad_answers(s):
        for f in('','error=access_denied','access_token=a b'):s.assertRaises(RuntimeError,A._adopt,f)
        s.assertRaises(A.LoginNeeded,A._adopt,'access_token=y0_WRONGWRONGWRONG');s.assertIsNone(A.info());s.assertRaises(A.LoginNeeded,A.playlists)
        A.FILE.write_bytes(b'junk');A._mem.update(read=False,d=None);s.assertIsNone(A.info())
    def test_lists(s):
        s.enter();l=A.playlists();s.assertEqual([(p['title'],p['count'],p['url']) for p in l],[('Мне нравится',600,'yandex-me:liked'),('Секрет',2,'yandex-me:1003')])
        n,t,full=P.fetch(None,'yandex_me','yandex-me:liked');s.assertEqual((len(t),full,t[0]['title'],t[-1]['title']),(600,True,'T0','T599'))
        n,t,full=P.fetch(None,'yandex_me','yandex-me:1003');s.assertEqual((n,[x['title'] for x in t],full),('Секрет',['T1','T2'],True))
        s.assertRaises(ValueError,A.fetch,'yandex-me:../x')
    def test_import_refresh_and_expiry(s):
        import json
        s.enter();w=Win();sy=P.install(w);_,t,_=A.fetch('yandex-me:1003');sy.create('Секрет',t[:1],'yandex_me','yandex-me:1003');sy.refresh('Секрет');spin(lambda:len(w.playlists['Секрет']['tracks'])==2)
        s.assertEqual(len(w.playlists['Секрет']['tracks']),2);s.assertNotIn(TOK,json.dumps(w.playlists));s.assertNotIn('77',json.dumps(w.playlists['Секрет']['import_src']))
        alive[0]=False;w.t.clear();sy.refresh('Секрет');spin(lambda:len(w.t)>1);s.assertIn('войдите ещё раз',w.t[-1]);s.assertTrue(A.info()['stale']);s.assertEqual(len(w.playlists['Секрет']['tracks']),2)
    def test_card(s):
        w=Win();c=U.YandexCard(w,QIcon());s.assertFalse(c.b_in.isHidden());s.assertTrue(c.b_lists.isHidden())
        got=[];A_login=A.login
        A.login=lambda cb,rect=None:(got.append(rect),cb(s.enter(),''),True)[2]
        try:c.lists=lambda:got.append('lists');c.sign_in();spin(lambda:'lists' in got,2)
        finally:A.login=A_login
        s.assertIn('Иван',c.state.text());s.assertTrue(c.b_in.isHidden());s.assertFalse(c.b_lists.isHidden())
        QMessageBox.question=staticmethod(lambda *a,**k:QMessageBox.StandardButton.Yes);c.sign_out();s.assertFalse(c.b_in.isHidden());s.assertFalse(A.FILE.exists())
    @unittest.skipUnless(os.environ.get('YA_WINDOW'),'окно входа: YA_WINDOW=папка с проверочной сборкой')
    def test_window(s):
        """Сервер, как Яндекс, отвечает 302 на music.yandex.ru/#access_token=…; отказ; отмена; папки убраны."""
        import http.server,threading
        class H(http.server.BaseHTTPRequestHandler):
            def do_GET(h):
                if h.path=='/wait':h.send_response(200);h.end_headers();return
                h.send_response(302);h.send_header('Location','https://music.yandex.ru/#'+('error=access_denied' if h.path=='/no' else f'access_token={TOK}&token_type=bearer&expires_in=9'));h.end_headers()
            def log_message(h,*a):pass
        sv=http.server.ThreadingHTTPServer(('127.0.0.1',0),H);threading.Thread(target=sv.serve_forever,daemon=True).start();A.__file__=os.path.join(os.environ['YA_WINDOW'],'x.py')
        for path in('/ok','/no','/wait'):
            r=[];A.AUTH=f'http://127.0.0.1:{sv.server_port}{path}';s.assertTrue(A.login(lambda *a:r.append(a)))
            if path=='/wait':spin(lambda:False,4);s.assertFalse(r);A.cancel_login()
            spin(lambda:r,20);print(path,r);s.assertTrue(r)
            s.assertEqual((bool(r[0][0]),bool(r[0][1])),{'/ok':(True,False),'/no':(False,True),'/wait':(False,False)}[path])
        g=lambda:list(Path(tempfile.gettempdir()).glob('echoes_ya_*'));spin(lambda:not g(),12);s.assertEqual(g(),[])
unittest.main()
