"""Запасные страницы онлайн-трека: удалён/18+/отрывок → другая; нет связи → без перебора; выбор человека держится."""
import json,sys,tempfile,time,unittest
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'app'))
import stream_core as S,online_search as O
Y='https://music.youtube.com/watch?v='
class T(unittest.TestCase):
    def setUp(self):
        self.err={};self.calls=[];self.cands=[]
        d=Path(tempfile.mkdtemp())
        def direct(p):
            self.calls.append(p)
            if p in self.err:
                e=self.err[p]
                if e is None:return None,{}
                raise RuntimeError(e)
            return f'https://cdn/{p[-5:]}?expire={int(time.time())+3600}',{'duration':200}
        for o,n,v in((S,'CACHE_FILE',d/'c.json'),(S.StreamResolver,'_direct',staticmethod(direct)),
                     (S.StreamResolver,'_find',staticmethod(lambda a,t,d,prefer=None:{'url':Y+'first','score':.95,'title':t,'artist':a})),
                     (O,'find_candidates',lambda *a,**k:list(self.cands)),(O,'find_best',lambda *a,**k:{'url':'https://soundcloud.com/x','score':.9,'title':'t','artist':'a'})):
            p=patch.object(o,n,v);p.start();self.addCleanup(p.stop)
        self.d=d;self.r=S.StreamResolver();self.t=S.make_track({'artist':'A','title':'Song','duration':200})
        self.cands=[{'url':Y+'first','score':.95},{'url':Y+'other','score':.9,'title':'Song','artist':'A'},{'url':Y+'worse','score':.5}]
    def go(self):return self.r._resolve_now(self.t)
    def test_age_gone_preview(self):
        for e in('Sign in to confirm your age','Video unavailable',None):
            self.setUp();self.err={Y+'first':e};o=self.go()
            self.assertEqual((o['page'],o['alt']),(Y+'other',1));self.assertNotIn(Y+'worse',self.calls)
            self.r.forget(self.t['path']);self.calls.clear();self.assertEqual(self.go()['page'],Y+'other');self.assertEqual(self.calls,[Y+'other'])
    def test_track_with_own_page(self):
        t={'path':S.path_for(Y+'mine'),'url':Y+'mine','artist':'A','title':'Song','duration':200};self.err={Y+'mine':'Private video'}
        self.assertEqual(self.r._resolve_now(t)['page'],Y+'first');self.r.forget(t['path']);self.calls.clear()
        self.assertEqual(self.r._resolve_now(t)['page'],Y+'first');self.assertEqual(self.calls,[Y+'first'])
    def test_no_network(self):
        self.err={Y+'first':'Read timed out'}
        with self.assertRaises(Exception) as c:self.go()
        self.assertEqual(S.error_kind(c.exception),'net');self.assertEqual(len(self.calls),1);self.assertFalse(self.r.bad)
    def test_busy_goes_to_soundcloud_and_not_bad(self):
        self.err={Y+'first':'Sign in to confirm you’re not a bot'};self.assertIn('soundcloud',self.go()['page']);self.assertFalse(self.r.bad)
    def test_all_fail(self):
        self.err={Y+'first':'Video unavailable',Y+'other':'Video unavailable','https://soundcloud.com/x':None}
        with self.assertRaises(Exception) as c:self.go()
        self.assertEqual(S.error_kind(c.exception),'gone')
    def test_played_badly(self):
        p=self.t['path'];o=self.go();self.r.cache[p]=o;self.r.page_failed(p);self.assertEqual(self.go()['page'],Y+'other')
    def test_choice(self):
        p=self.t['path'];self.r.choose(p,{'url':Y+'pick','title':'Song','score':.6});self.assertEqual(self.go()['page'],Y+'pick')
        self.assertTrue(self.r.chosen(p).get('user'));self.assertEqual(S.StreamResolver()._resolve_now(self.t)['page'],Y+'pick')
        self.r.choose(p,None);self.assertEqual(self.go()['page'],Y+'first')
    def test_versions(self):
        P=O.version_penalty
        self.assertEqual(P('Alive','Alive'),0);self.assertEqual(P('Undercover','Undercover'),0);self.assertGreater(P('Song (Live)','Song'),0)
        self.assertGreater(P('Song','Song (Remix)'),0);self.assertEqual(P('Song (Remix)','Song Remix'),0)
    def test_journal(self):
        self.err={Y+'first':'Video unavailable'};self.r._work(self.t,head=False);row=json.loads((self.d/'stream_log.jsonl').read_text('utf-8').splitlines()[-1])
        self.assertTrue(row['ok']);self.assertEqual(row['alt'],1)
unittest.main()
