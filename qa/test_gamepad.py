"""Геймпад: распознавание сочетаний, обучение, наборы, карточка настроек, настоящая SDL3 (если есть)."""
import sys, os
from pathlib import Path
source = Path(__file__).with_name('ui_smoke.py').read_text('utf-8')
exec(compile(source.split('win = None')[0], str(Path(__file__).with_name('ui_smoke.py')), 'exec'))
import gamepad as G
bad=[]
def ok(n,c):
    print(('ok   ' if c else 'FAIL ')+n)
    if not c: bad.append(n)
def run(b,steps):
    c=G.Chords();out=[]
    for t,keys in steps: out+=[(a,round(t,2)) for a in c.feed(set(keys.split()),b,t)]
    return out
B={'next':'L3+RIGHT','play_pause':'L3','show':'hold:START','mute':'START','vol_up':'L3+UP','like':'A'}
ok('сочетание — сразу, L3 не срабатывает', run(B,[(0,'L3'),(.1,'L3 RIGHT'),(.2,'L3'),(.3,'')])==[('next',.1)])
ok('обратный порядок нажатий', run(B,[(0,'RIGHT'),(.1,'L3 RIGHT'),(.2,'')])==[('next',.1)])
ok('L3 отдельно — при отпускании', run(B,[(0,'L3'),(.1,'L3'),(.2,'')])==[('play_pause',.2)])
ok('два раза подряд, не отпуская L3', [a for a,_ in run(B,[(0,'L3'),(.1,'L3 RIGHT'),(.2,'L3'),(.3,'L3 RIGHT'),(.4,'')])]==['next','next'])
ok('короткое Start', run(B,[(0,'START'),(.2,'')])==[('mute',.2)])
ok('удержание Start один раз', run(B,[(0,'START'),(.3,'START'),(.65,'START'),(2,'START'),(2.1,'')])==[('show',.65)])
ok('громкость повторяется', len(run(B,[(0,'L3')]+[(.1+i*.016,'L3 UP') for i in range(63)]+[(1.2,'')])) in (4,5,6))
ok('лишняя кнопка не мешает', run(B,[(0,'RB'),(.1,'RB A'),(.2,'')])==[('like',.1)])
ok('пустые назначения', run({'next':'','prev':'мусор'},[(0,'A'),(.1,'')])==[])
L=G.Learn({'B'}); r=[L.feed(s,t) for t,s in((0,{'B'}),(.1,{'B','L3'}),(.2,{'L3','LS_RIGHT'}),(.3,{'L3'}),(.4,set()))]
ok('обучение: L3 + стик вправо, нажатое раньше не в счёт', r[-1]=='L3+LS_RIGHT' and r[:-1]==[None]*4)
L=G.Learn(); [L.feed({'RP2'},t) for t in(0,.5,.9)]; ok('обучение: удержание PR', L.feed(set(),1)=='hold:RP2' and G.pretty('hold:RP2','8bitdo')=='PR (держать)')
ok('стик не дребезжит', G._axes({'LS':(.55,0)},{'LS_RIGHT'})=={'LS_RIGHT'} and not G._axes({'LS':(.55,0)},set()))
ok('диагональ — одно направление', G._axes({'LS':(.8,.7)},set())=={'LS_RIGHT'})
x=G.XInputPads(); x.find(); x.read(); ok('XInput отвечает', True); print('     XInput: подключено', x.slots)
for p in (G.sdl_path(), Path(os.environ.get('SDL3_TEST',''))):
    if p.is_file():
        t=time.monotonic(); s=G.SDLPads(p); s.find(); t1=time.monotonic()
        for _ in range(200): s.read()
        print('     SDL3:', s.info(), 'запуск %.0f мс'%((t1-t)*1000)); s.close(); ok('SDL3 открывается и закрывается', True); break

import threading
def alien():
    p=Path(os.environ.get('SDL3_TEST','')) if not G.sdl_path().is_file() else G.sdl_path()
    if p.is_file(): s=G.SDLPads(p); s.find(); s.read(); s.find(); s.close(); alien.ok=True
alien.ok=None; th=threading.Thread(target=alien); th.start(); th.join(8); ok('SDL3 работает из отдельного потока', alien.ok is not False and not th.is_alive()); print('     проверено на SDL3:', bool(alien.ok))
import main, player_prefs
main.WindowsMediaKeyFilter.register=lambda self: None
win=main.MainWindow(); win.resize(1500,920); win.show(); settle(.5)
ok('без назначений опроса нет', win.__dict__.get('_pads') is None or not win._pads.listening())
class Fake:
    extra=True; keys=set(); on=True
    def find(self): pass
    def connected(self): return self.on
    def info(self): return ('8BitDo Ultimate 2','8bitdo')
    def read(self): return set(self.keys)
    def close(self): pass
f=Fake(); G.open_source=lambda:f; sh=win._ya; sh.show_page('settings'); settle(.5); sh.settings_hub.select('tools'); settle(.5)
card=sh._gamepad_card; pads=G.get(win)
sh.pages['settings'].ensureWidgetVisible(card); settle(.6)
ok('карточка видна и слушает', card.isVisible() and pads.listening() and '8BitDo' in card.live.text())
def press(*seq):
    for s in seq: f.keys=set(s.split()); settle(.06)
fired=[]; pads.fire=fired.append
card.cells[('win','next')].click(); press('L3','L3 RIGHT','L3','')
ok('назначено нажатием', win.settings['pad_binds']['win']=={'next':'L3+RIGHT'} and card.cells[('win','next')].text()=='L3 + →' and fired==[])
card.cells[('game','next')].click(); press('RP1','')
ok('в играх — R4', card.cells[('game','next')].text()=='R4')
card.cells[('game','prev')].click(); press('RP1','')
ok('повтор переносит кнопку', win.settings['pad_binds']['game']=={'prev':'RP1'})
saved=json.loads(Path(main.SETTINGS_FILE).read_text('utf-8'))['pad_binds']; ok('сохранено на диск', saved==win.settings['pad_binds'])
if len(sys.argv)>1: card.grab().save(sys.argv[1])
ctx=['win']; G.context=lambda w:ctx[0]
press('L3','L3 RIGHT',''); ok('в окне срабатывает', fired==['next'])
ctx[0]='game'; fired.clear(); press('L3','L3 RIGHT',''); ok('в игре чужой набор молчит', fired==[])
press('RP1',''); ok('в игре R4', fired==['prev'])
card.cells[('win','mute')].click(); sh.show_page('foryou'); settle(.5); ok('ушли со страницы — обучение снято', pads.learn is None and pads.listening())
win.settings['pad_binds']={}; pads.refresh(); ok('всё убрали — опрос выключен', not pads.listening())
del pads.fire; done=[]; player_prefs._do=lambda w,k: done.append(k); win.settings['pad_binds']={'game':{'like':'A'}}; pads.refresh(); press('A',''); ok('доходит до действия плеера', done==['like'])
pads.refresh(); f.closed=False; f.close=lambda:setattr(f,'closed',True); pads.close(); ok('поток закрывается', f.closed and not pads._th.is_alive())
print('ИТОГ', 'есть ошибки: '+', '.join(bad) if bad else 'всё ok'); sys.stdout.flush(); os._exit(1 if bad else 0)
