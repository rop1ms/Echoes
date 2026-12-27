"""YouTube Music ответил пустой страницей — плеер повторяет, а не решает, что исполнителя там нет."""
import os,sys,tempfile,unittest,json
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'app'))
import data_home
D=Path(tempfile.mkdtemp());data_home.root=lambda:D
import online_search as O
O._DISCO_DIR=D/'c';O.time.sleep=lambda s:None
ART={'name':'X','albums':{'results':[{'title':'star','year':'2025','browseId':'M1'}]},'singles':{'results':[]},'songs':{'browseId':'VL1'}}
class Y:
    def __init__(s,fail):s.fail=fail;s.n=0
    def _f(s):
        s.n+=1
        if s.fail[0]>0:s.fail[0]-=1;raise KeyError('header')
    def get_artist(s,b):s._f();return ART
    def get_album(s,b):s._f();return {'title':'star','artists':[{'name':'X'}],'tracks':[{'videoId':'v','title':'a','duration_seconds':9}]}
    def get_playlist(s,b,limit=None):s._f();return {'tracks':[{'videoId':'v','title':'a','artists':[{'name':'X'}]}]}
    def search(s,q,filter=None,limit=20):
        if filter=='albums':return [{'title':'star','browseId':'M1','type':'Album','year':'2025','artists':[{'name':'X','id':'U'}]},{'title':'one','browseId':'M2','type':'Single','year':'2024','artists':[{'name':'X'}]},{'title':'чужой','browseId':'M3','artists':[{'name':'Zed'}]}]
        return [{'videoId':'v','title':'a','artists':[{'name':'X'}]},{'videoId':'w','title':'b','artists':[{'name':'Zed'}]}]
class T(unittest.TestCase):
    def setUp(s):
        import shutil;shutil.rmtree(D/'c',ignore_errors=True);O._ytm_clients.clear();s.fail=[0];s.made=[]
        def mk(lang='ru'):
            if lang not in O._ytm_clients:O._ytm_clients[lang]=Y(s.fail);s.made.append(lang)
            return O._ytm_clients[lang]
        O.ytm_client=mk
    def test_one_and_two_failures(s):
        for n in(1,2):
            s.setUp();s.fail[0]=n;d=O.ytm_discography('U',name='X');s.assertEqual([a['title'] for a in d['albums']],['star'],n)
            s.assertEqual(s.made,['ru','ru'] if n==1 else ['ru','ru','en'])
            s.setUp();s.fail[0]=n;s.assertEqual(len(O.ytm_album('M1')['tracks']),1)
            s.setUp();s.fail[0]=n;s.assertEqual(len(O.ytm_all_songs('U',name='X')),1)
    def test_dead_page_uses_search_and_is_not_cached(s):
        s.fail[0]=99;d=O.ytm_discography('U',name='X');s.assertEqual(([a['title'] for a in d['albums']],[a['title'] for a in d['singles']]),(['star'],['one']))
        s.assertEqual([t['title'] for t in O.ytm_all_songs('U',name='X')],['a']);s.assertFalse(list((D/'c').glob('*')) if (D/'c').exists() else [])
        s.assertEqual(O.ytm_discography('U'),{})
        s.fail[0]=0;s.assertNotIn('by_search',O.ytm_discography('U',name='X'))
    def test_empty_cache_is_ignored(s):
        (D/'c').mkdir(parents=True);(D/'c'/'disco_U.json').write_text(json.dumps({'name':'X','albums':[],'singles':[],'songs_id':None,'_ts':O.time.time()}),'utf-8')
        s.assertTrue(O.ytm_discography('U',name='X')['albums'])
unittest.main()
