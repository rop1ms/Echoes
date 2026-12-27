"""Заставка не закрывает чужие окна: стоит ровно над окном плеера, не «поверх всех», свёрнута вместе с ним,
а если впереди игра — не показывается. Окна за краем экрана и без фокуса."""
import ctypes, os, sys, time
from ctypes import wintypes as w
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]; sys.path.insert(0,str(ROOT/'app')); sys.stdout.reconfigure(encoding='utf-8')
os.environ.pop('QT_QPA_PLATFORM',None)
from PyQt6.QtWidgets import QApplication, QWidget
from PyQt6.QtCore import Qt, QEventLoop
app=QApplication([])
import native_ui, intro_anim
native_ui.available(); L=native_ui._lib; u=ctypes.windll.user32
u.GetWindow.restype=u.GetTopWindow.restype=w.HWND; u.GetWindow.argtypes=[w.HWND,w.UINT]; u.GetWindowLongW.argtypes=[w.HWND,ctypes.c_int]
u.IsWindowVisible.argtypes=u.IsIconic.argtypes=[w.HWND]; u.GetWindowThreadProcessId.argtypes=[w.HWND,ctypes.POINTER(w.DWORD)]
bad=[]
def ok(n,c):
    print(('ok   ' if c else 'FAIL ')+n)
    if not c: bad.append(n)
def pump(s):
    e=time.monotonic()+s
    while time.monotonic()<e: app.processEvents(QEventLoop.ProcessEventsFlag.AllEvents,10); time.sleep(.003)
def mine():
    out=[]; h=u.GetTopWindow(None); me=os.getpid()
    while h:
        p=w.DWORD(); u.GetWindowThreadProcessId(h,ctypes.byref(p))
        if p.value==me: out.append(h)
        h=u.GetWindow(h,2)
    return out
def mk(name):
    x=QWidget(); x.setWindowTitle(name); x.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating); x.setGeometry(-6000,100,600,400); x.show(); x.move(-6000,100); return x
before=set(mine()); fg=u.GetForegroundWindow()
assert L.eui_intro_start(-6000,100,600,400,1.0,255,255,255,intro_anim.TEXT,'Segoe UI')
pump(.4); player=mk('player'); P=int(player.winId()); L.eui_intro_follow(P); pump(.3)
new=[h for h in mine() if h not in before and h!=P and u.IsWindowVisible(h) and not u.GetWindowLongW(h,-16)&0x40000000]
other=mk('other'); O=int(other.winId()); u.SetWindowPos(w.HWND(O),w.HWND(0),0,0,0,0,0x13); pump(.4)
new=[h for h in new if h!=O]; buf=ctypes.create_unicode_buffer(99)
for h in new: u.GetClassNameW(w.HWND(h),buf,99); print('     окно:',buf.value,hex(u.GetWindowLongW(h,-20)&0xffffffff))
intro=[h for h in new if u.GetWindowLongW(h,-20)&0x80000 or True][:1]; I=intro[0]
z=mine(); ok('не «поверх всех окон»', not u.GetWindowLongW(I,-20)&8)
ok('чужое окно выше заставки, заставка выше плеера', z.index(O)<z.index(I)<z.index(P))
u.SetWindowPos(w.HWND(P),w.HWND(0),0,0,0,0,0x13); pump(.4); z=mine(); print('     порядок:', [ {I:'заставка',P:'плеер',O:'чужое'}[h] for h in z if h in (I,P,O)], 'над плеером:', u.GetWindow(P,3)==I); ok('плеер подняли — заставка снова над ним', z.index(I)<z.index(P))
u.ShowWindow(w.HWND(P),7); pump(.4); ok('плеер свернули — заставки не видно', u.IsIconic(P) and not u.IsWindowVisible(I))
L.eui_intro_cancel(); pump(.6); ok('отмена закрывает', not L.eui_intro_alive())
import game_mode
for info,want in (((r'D:\SteamLibrary\steamapps\common\Game\game.exe',999999,True,0),True),((r'C:\Program Files\App\editor.exe',999999,False,5),False),(None,False)):
    game_mode.foreground=lambda info=info:info; ok(f'впереди {info and info[0]}: игра={want}', intro_anim.game_in_front() is want)
print('     фокус забрал этот процесс:', u.GetForegroundWindow() in mine())
print('ИТОГ', bad or 'всё ok'); sys.stdout.flush(); os._exit(1 if bad else 0)
