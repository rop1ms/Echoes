"""main.py запускается целиком (блок __main__): обычно и когда впереди игра (тогда — свёрнутым, без заставки)."""
import os, subprocess, sys, tempfile, json
from pathlib import Path
APP=Path(__file__).resolve().parents[1]/'app'; sys.stdout.reconfigure(encoding='utf-8')
CODE=r'''
import sys,runpy,types,os,threading
sys.stdout.reconfigure(encoding='utf-8'); sys.path.insert(0,APP); sys.argv=['main.py']
import socket
def no(*a,**k): raise OSError('сеть закрыта')
socket.socket.connect=no; socket.getaddrinfo=no
import single_instance
single_instance.claim=lambda *a,**k:types.SimpleNamespace(**{'attach':lambda *a:None,'bind':lambda *a:None,'release':lambda *a:None})
import game_mode
if GAME: game_mode.foreground=lambda:(r'D:\SteamLibrary\steamapps\common\G\g.exe',4,True,0)
import intro_anim; started=[]; intro_anim.start_native=lambda:(started.append(1),False)[1]; op=intro_anim.play; intro_anim.play=lambda w:(started.append(2),op(w))[1]
from PyQt6.QtCore import QTimer
from PyQt6.QtWidgets import QApplication
ex=QApplication.exec
def run(*a):
    def look():
        w=[x for x in QApplication.topLevelWidgets() if type(x).__name__=='MainWindow'][0]
        print('ИТОГО',bool(started),w.isMinimized(),w.isVisible(),flush=True); os._exit(0)
    QTimer.singleShot(5000,look); return ex()
QApplication.exec=run
runpy.run_path(os.path.join(APP,'main.py'),run_name='__main__')
'''
bad=0
ps=[]
for game in (False,True):
    d=tempfile.mkdtemp(prefix='echoes-start-'); (Path(d)/'Echoes').mkdir()
    (Path(d)/'Echoes'/'settings.json').write_text(json.dumps({'onboarded':True,'discord_rpc':False,'media_session':False,'volume':0,'keybinds_global':False,'theme':'Echoes Music','language':'ru'}),'utf-8')
    env=dict(os.environ,USERPROFILE=d,HOME=d,APPDATA=d+r'\r',LOCALAPPDATA=d+r'\l',QT_QPA_PLATFORM='offscreen',PYTHONUTF8='1')
    ps.append((game,subprocess.Popen([sys.executable,'-B','-c',f'APP={str(APP)!r}\nGAME={game}\n'+CODE],env=env,cwd=str(APP),stdout=subprocess.PIPE,stderr=subprocess.STDOUT)))
for game,p in ps:
    out=p.communicate(timeout=60)[0].decode('utf-8','replace'); line=[l for l in out.split('\n') if l.startswith('ИТОГО')]
    want='ИТОГО False True' if game else 'ИТОГО True False True'
    good=bool(line) and line[0].startswith(want) and 'Traceback' not in out
    print('ok  ' if good else 'FAIL','игра впереди' if game else 'обычно',line, [l for l in out.split('\n') if l.startswith(('[intro]','[gamepad]','[mem]','[playlist sync]','[prefs]','[single]'))]); bad+=not good
    if not good: print(out[-2500:])
sys.exit(bad)
