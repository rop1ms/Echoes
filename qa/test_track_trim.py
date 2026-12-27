"""«Обрезать…»: точность на всех форматах, теги/обложка/текст, замена с откатом (в том числе играющего файла), копия."""
import json,os,subprocess,sys,tempfile,threading,time,types,unittest,hashlib
from pathlib import Path
os.environ['QT_QPA_PLATFORM']='offscreen'
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'app'))
import data_home
D=Path(tempfile.mkdtemp());data_home.root=lambda:D/'home'
import numpy as np,mutagen
from PyQt6.QtWidgets import QApplication,QMainWindow
from PyQt6.QtCore import QObject,pyqtSignal,QEventLoop,QTimer
app=QApplication([])
import track_trim as TT,daw_dsp
FF=daw_dsp.ffmpeg_exe()
LRC='[ti:x]\n[00:02.00]рано\n[00:06.50]<00:06.50>раз <00:07.00>два\n[00:12.00][00:07.50]припев\n[00:15.00]поздно'
def ff(*a):subprocess.run([FF,'-v','error','-y',*a],check=True)
CODECS={'mp3':['-c:a','libmp3lame','-q:a','4'],'flac':['-c:a','flac','-sample_fmt','s32'],'wav':['-c:a','pcm_s24le'],'m4a':['-c:a','aac','-b:a','192k'],'ogg':['-c:a','libvorbis'],'opus':['-c:a','libopus','-b:a','128k']}
def make(ext,name='a'):
    """20 с: каждую секунду своя высота, поэтому видно, тот ли кусок вырезан."""
    f=D/f'{name}.{ext}'
    ff('-f','lavfi','-i',"aevalsrc='0.3*sin(2*PI*(300+100*floor(t))*t)':d=20:s=48000",*CODECS[ext],str(f));return f
def pitch(f,at):
    x=daw_dsp.decode(f,sr=48000,channels=1,start=at,dur=.3)[:,0];s=np.abs(np.fft.rfft(x*np.hanning(x.size)));return s.argmax()*48000/x.size
PNG=bytes.fromhex('89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c4890000000d49444154789c6360000002000001e221bc330000000049454e44ae426082')
def tag(f):
    from mutagen.id3 import ID3,TIT2,TPE1,APIC,USLT,SYLT;from mutagen.flac import Picture
    m=mutagen.File(f);e=f.suffix
    if e in('.mp3','.wav'):
        if m.tags is None:m.add_tags()
        for x in(TIT2(encoding=3,text='Песня'),TPE1(encoding=3,text='Кто'),APIC(encoding=3,mime='image/png',type=3,data=PNG),USLT(encoding=3,lang='rus',desc='',text=LRC),SYLT(encoding=3,lang='rus',format=2,type=1,text=[('а',2000),('б',6500)])):m.tags.add(x)
    elif e=='.m4a':m['\xa9nam']='Песня';m['\xa9ART']='Кто';m['\xa9lyr']=LRC;m['covr']=[mutagen.mp4.MP4Cover(PNG,mutagen.mp4.MP4Cover.FORMAT_PNG)]
    else:
        m['title']='Песня';m['artist']='Кто';m['lyrics']=LRC
        if e=='.flac':p=Picture();p.data=PNG;p.type=3;p.mime='image/png';m.add_picture(p)
    m.save()
def facts(f):
    m=mutagen.File(f);e=Path(f).suffix
    if e in('.mp3','.wav'):return str(m.tags['TIT2']),str(m.tags['TPE1']),m.tags.getall('USLT')[0].text,len(m.tags.getall('APIC')),[x[1] for x in m.tags.getall('SYLT')[0].text]
    if e=='.m4a':return m['\xa9nam'][0],m['\xa9ART'][0],m['\xa9lyr'][0],len(m['covr']),None
    return m['title'][0],m['artist'][0],m['lyrics'][0],len(m.pictures) if e=='.flac' else 1,None
def sha(f):return hashlib.sha1(Path(f).read_bytes()).hexdigest()
class Br(QObject):call=pyqtSignal(object)
class Eng:
    def __init__(s):s.current_path='';s.on=False;s.p=0;s._preload_cache={};s._preload_urls={};s.log=[];s.h=None
    def is_playing(s):return s.on
    def get_position(s):return s.p
    def stop(s):
        s.on=False;s.log.append('stop')
        if s.h:QTimer.singleShot(300,s.h.close)          # как VLC: файл отпускается не сразу
    def pause(s):s.on=False
    def load(s,p,autoplay=False,start_sec=0):s.log.append((autoplay,round(start_sec,1)))
class Win(QMainWindow):
    def __init__(s,f):
        super().__init__();s._ui_bridge=Br();s._ui_bridge.call.connect(lambda fn:fn());s.engine=Eng();s.cur=None;s.lyr={};s.msgs=[];s.settings={'ya_layout':'x'}
        s.library=[{'path':str(f),'title':'Песня','artist':'Кто','duration':20.0}];s.pl=[dict(s.library[0])]
    def _all_track_dicts(s,p):return [t for t in s.library+s.pl if t['path']==p]
    def _current_track(s):return s.cur
    def _lyrics_cache(s):return s.lyr
    def _save_library(s):pass
    def _save_playlists(s):pass
    def _library_changed_refresh(s):pass
    def _load_lyrics(s):s.msgs.append('lyr')
    def _set_playing_ui(s,x):pass
    def _toast(s,x):s.msgs.append(x)
    def _register_track(s,p):s.library.append({'path':p,'title':'','artist':'','duration':TT.duration(p)})
LYRICS_CACHE_FILE='x'
def save_json(*a):pass
def run(fn):
    out=[];e=QEventLoop();fn(lambda *a:(out.append(a),e.quit()));QTimer.singleShot(20000,e.quit);out or e.exec();return out[0]
class T(unittest.TestCase):
    def test_formats(self):
        def one(ext):
            f=make(ext);tag(f);d=D/f'cut.{ext}';TT.cut(f,d,5.0,13.0);tol=.001 if ext in('flac','wav') else .08
            n=TT.duration(d);assert abs(n-8)<=tol,(ext,n)
            for at in(.4,3.4,7.4):
                w=(300+100*int(5+at))
                assert abs(pitch(d,at)-w)<12 or ext=='x',(ext,at,pitch(d,at),w)
            t,a,l,pics,sy=facts(d);assert (t,a,pics)==('Песня','Кто',1),(ext,t,a,pics);assert '[00:01.50]<00:01.50>раз <00:02.00>два' in l and 'рано' not in l and 'поздно' not in l and '[00:07.00][00:02.50]припев' in l,(ext,l)
            if sy is not None:assert sy==[1500],(ext,sy)
            if ext in('flac','wav'):
                x=daw_dsp.decode(f,sr=48000,channels=1,start=5,dur=8);y=daw_dsp.decode(d,sr=48000,channels=1);assert len(y)==384000 and np.array_equal(x[:len(y)],y),ext
                assert mutagen.File(d).info.bits_per_sample==24
        err=[]
        def w(e):
            try:one(e)
            except Exception as x:err.append((e,repr(x)))
        th=[threading.Thread(target=w,args=(e,)) for e in CODECS]
        for t in th:t.start()
        for t in th:t.join()
        self.assertEqual(err,[])
    def test_replace_twice_and_back(self):
        f=make('mp3','rep');tag(f);h0=sha(f);p=str(f);(D/'rep.lrc').write_text(LRC,'utf-8');w=Win(f)
        w.lyr[p]={'text':LRC,'synced':True};w.cur=w.library[0];w.engine.current_path=p;w.engine.on=True;w.engine.p=9.0;w.engine.h=open(p,'rb')
        self.assertEqual(run(lambda d:TT.replace(w,p,5,15,d)),('',))
        self.assertAlmostEqual(w.library[0]['duration'],10,delta=.1);self.assertAlmostEqual(w.pl[0]['duration'],10,delta=.1);self.assertEqual(w.engine.log,['stop',(True,4.0)])
        self.assertIn('[00:01.50]',w.lyr[p]['text']);self.assertIn('[00:01.50]',(D/'rep.lrc').read_text('utf-8'));self.assertTrue(TT.backup_of(p))
        w.engine.h=None;self.assertEqual(run(lambda d:TT.replace(w,p,2,6,d)),('',));self.assertAlmostEqual(TT.duration(p),4,delta=.1)
        self.assertEqual(run(lambda d:TT.restore(w,p,d)),('',));self.assertEqual(sha(p),h0);self.assertEqual(w.lyr[p]['text'],LRC);self.assertEqual((D/'rep.lrc').read_text('utf-8'),LRC)
        self.assertIsNone(TT.backup_of(p));self.assertEqual([x.name for x in(D/'home'/'trim_backup').iterdir() if x.suffix=='.mp3'],[]);self.assertEqual(list(D.glob('.echoes-trim*')),[])
    def test_busy_file_untouched(self):
        f=make('wav','busy');p=str(f);h0=sha(f);w=Win(f)
        with open(p,'rb'):e=run(lambda d:TT.replace(w,p,1,5,d))[0]
        self.assertIn('занят',e);self.assertEqual(sha(p),h0);self.assertEqual(list(D.glob('.echoes-trim*')),[]);self.assertEqual(w.library[0]['duration'],20.0)
    def test_broken(self):
        f=D/'bad.mp3';f.write_bytes(b'nope'*999);w=Win(f);e=run(lambda d:TT.replace(w,str(f),1,5,d))[0];self.assertTrue(e);self.assertEqual(f.read_bytes(),b'nope'*999);self.assertIsNone(TT.backup_of(f))
    def test_copy(self):
        f=make('m4a','cp');tag(f);h0=sha(f);w=Win(f);e,n=run(lambda d:TT.save_copy(w,str(f),5,13,'Мой кусок',d));self.assertEqual(e,'');self.assertEqual(Path(n).name,'cp (фрагмент).m4a')
        self.assertEqual(facts(n)[0],'Мой кусок');self.assertEqual(sha(f),h0);self.assertEqual((w.library[-1]['title'],w.library[-1]['artist']),('Мой кусок','Кто'));self.assertTrue(TT.copy_name(f).endswith('(фрагмент 2).m4a'))
    def test_time(self):
        self.assertEqual([TT.parse(x) for x in('1:02.5','62,5','0:03','x','')],[62.5,62.5,3,None,None]);self.assertEqual(TT.fmt(62.54),'1:02.5');self.assertEqual(TT.fmt(59.96),'1:00.0')
    def test_dialog(self):
        import trim_ui
        f=make('flac','dlg');w=Win(f);d=trim_ui.TrimDialog(w,w.library[0]);d.resize(780,500);d.show()
        e=QEventLoop();QTimer.singleShot(2500,e.quit);e.exec();self.assertGreater(len(d.wave.v),500);self.assertFalse(d.b_rep.isEnabled())
        d.e_a.setText('0:04');d.e_a.editingFinished.emit();d.e_b.setText('0:12.5');d.e_b.editingFinished.emit();self.assertEqual((d.wave.a,d.wave.b),(4,12.5));self.assertTrue(d.b_rep.isEnabled())
        d.wave.set_range(15,12.5,'a');self.assertEqual((d.wave.a,d.wave.b),(11.5,12.5));d.wave.set_range(4,1,'b');self.assertEqual((d.wave.a,d.wave.b),(4,5));d.wave.set_range(4,12.5)
        if os.environ.get('SHOT'):d.grab().save(os.environ['SHOT'])
        d._replace();e=QEventLoop();d.finished.connect(e.quit);QTimer.singleShot(9000,e.quit);e.exec();self.assertAlmostEqual(TT.duration(f),8.5,delta=.01)
unittest.main()
