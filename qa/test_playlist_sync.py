"""Онлайн-импорт, обновление плейлиста, профиль Яндекса и лайки разом — без сети."""
import sys, os
from pathlib import Path
source = Path(__file__).with_name('ui_smoke.py').read_text('utf-8')
exec(compile(source.split('win = None')[0], str(Path(__file__).with_name('ui_smoke.py')), 'exec'))
import main, playlist_sync as P, json
from PyQt6.QtWidgets import QMessageBox
main.WindowsMediaKeyFilter.register = lambda self: None
win = main.MainWindow(); win.resize(1400,900)
win.library=[{'path':str(audit_home/f'{i}.mp3'),'title':f'Song {i}','artist':f'Artist {i}','duration':180} for i in range(5)]
win.show(); settle(.4); sh=win._ya; bad=[]
def ok(n,c):
    print(('ok   ' if c else 'FAIL ')+n); c or bad.append(n)
R=[{'title':f'Song {i}','artist':f'Artist {i}, Guest','duration':181,'album':'','cover':''} for i in range(8)]
state={'r':R,'full':True}
P.fetch=lambda w,p,u:('Яндекс',list(state['r']),state['full'])
s=P.install(win); a=s.create('Мой',R,'yandex','https://music.yandex.ru/users/x/playlists/1'); pl=win.playlists['Мой']
ok('8 треков, 5 своих', len(a)==8 and sum(1 for t in a if not t.get('stream'))==5)
ok('онлайн-путь', pl['tracks'][7]['path'].startswith('stream:find:'))
win.playlist_remove_rows('Мой',[2])
new={'title':'Fresh','artist':'New','duration':100,'album':'','cover':''}
state['r']=[new]+R+[dict(new,title='Last')]
s.refresh('Мой'); settle(.6); names=[t['title'] for t in pl['tracks']]; print(names)
ok('новые на своих местах, убранный не вернулся', names[0]=='Fresh' and names[-1]=='Last' and 'Song 2' not in names and len(names)==9)
s.refresh('Мой'); settle(.5); ok('повтор ничего не добавил', len(pl['tracks'])==9)
asked=[]
QMessageBox.question=staticmethod(lambda *x,**k:(asked.append(x[2]),QMessageBox.StandardButton.Yes)[1])
state['r']=state['r'][:-3]; state['full']=False; s.refresh('Мой'); settle(.5); ok('неполный список — ничего не удалять', not asked and len(pl['tracks'])==9)
state['full']=True; s.refresh('Мой'); settle(.5); ok('исчезнувшие — после вопроса', len(asked)==1 and len(pl['tracks'])==6)
state['r']=state['r']+[dict(new,title='Auto')]; s.auto(); settle(.4); ok('сутки не прошли — не обновлять', len(pl['tracks'])==6)
pl['import_src']['updated']=0; s.auto(); settle(.5); ok('раз в день сам', len(pl['tracks'])==7)
pl['import_src']['updated']=0; state['r']=[]; s.auto(); settle(.4); ok('пустой ответ не портит', len(pl['tracks'])==7)
# играет этот плейлист — новое в конец
win.queue_context='Мой'; win.current_index=1; cur=sh.current_track(); state['r']=[dict(new,title='Top')]+[{'title':t['title'],'artist':t['artist'],'duration':1} for t in pl['tracks']]
s.refresh('Мой'); settle(.5); ok('играющий трек не сбился', sh.current_track() is cur and pl['tracks'][-1]['title']=='Top')
win.queue_context='library'
# лайки: 2000 треков
import time
win.playlists['Big']={'tracks':[{'path':f'stream:find:a\x1ft{i}\x1f1','title':f't{i}','artist':'a','duration':1,'stream':True} for i in range(2000)],'desc':'','cover':''}
win.playlists[__import__('yamusic_theme').LIKED]={'tracks':[dict(win.playlists['Big']['tracks'][5])],'desc':'','cover':''}
t=time.perf_counter(); n=sh.like_playlist('Big'); print('лайк 2000:',round((time.perf_counter()-t)*1000),'мс')
L=win.playlists[__import__('yamusic_theme').LIKED]['tracks']
ok('1999 новых без повтора', n==1999 and len(L)==2000 and L[0]['title']=='t0')
sh.unlike_playlist('Big'); ok('отмена оставила старый лайк', [x['title'] for x in win.playlists[__import__('yamusic_theme').LIKED]['tracks']]==['t5'])
ok('профиль', P.yandex_profile('https://music.yandex.ru/users/ab.c/playlists')=='ab.c' and P.yandex_profile('music.yandex.ru/users/ab')=='ab' and not P.yandex_profile('https://music.yandex.ru/users/ab/playlists/3') and not P.yandex_profile('https://evil.ru/users/ab'))
# окно
from spotify_import import SpotifyImportDialog
d=SpotifyImportDialog(win,provider='yandex'); d._src_next=('yandex','https://music.yandex.ru/users/x/playlists/9'); d._on_fetched('Окно',{'tracks':R,'warning':''}); d.c_like.setChecked(True); d.btn_online.click(); settle(.2)
print(d.status.text()); ok('окно: плейлист и источник', win.playlists['Окно']['import_src']['url'].endswith('/9') and len(win.playlists['Окно']['tracks'])==8)
P.fetch=lambda w,p,u:('n',R,True) if u.endswith('1') else (_ for _ in ()).throw(RuntimeError('x'))
d._src_next=('yandex','u'); d._on_fetched('ivan',{'playlists':[{'title':'Один','count':8,'url':'u/1'},{'title':'Закрыт','count':2,'url':'u/2'}]}); d.resize(760,640); d.grab().save(str(ROOT/'shots'/'import.png'))
d.btn_online.click(); settle(.6); print(d.status.text()); ok('профиль: один добавлен, закрытый назван', 'Один' in win.playlists and 'Закрыт' in d.status.text() and 'Закрыт' not in win.playlists)
print('упало:',bad); sys.stdout.flush(); os._exit(1 if bad else 0)
