"""Меню и коллекция не смешиваются: своя история, своё последнее место, «Назад» не выходит из ветки."""
import sys, os
from pathlib import Path
source = Path(__file__).with_name('ui_smoke.py').read_text('utf-8')
exec(compile(source.split('win = None')[0], str(Path(__file__).with_name('ui_smoke.py')), 'exec'))
import main
main.WindowsMediaKeyFilter.register=lambda self: None
win=main.MainWindow(); win.resize(1500,920)
win.library=[{'path':str(audit_home/f'{i}.wav'),'title':f'П {i}','artist':f'Артист {i%5}','album':f'Альбом {i%4}','duration':180} for i in range(40)]
win.playlists={'Вечер':{'tracks':win.library[:30]}}; win.show(); settle(.6)
sh=win._ya; lay=sh.ph; sh._dirty.update(sh.pages); bad=[]
def ok(n,c):
    print(('ok   ' if c else 'FAIL ')+n, '' if c else (sh._cur_page, sh.__dict__.get('_zone'), sh.__dict__.get('_page_hist')))
    if not c: bad.append(n)
def menu(): lay.open_planet(); settle(.4)
def lib(): lay.toggle_page('collection'); settle(.4)
P=lambda: sh._cur_page
lib(); ok('коллекция открывается сама собой', P()=='collection')
menu(); sh.show_page('albums'); settle(.2); sh.open_album('альбом 2'); settle(.3); lib(); ok('альбом из меню не попадает в коллекцию', P()=='collection')
menu(); ok('меню — снова «Альбомы»', P()=='albums' and lay.overlay.kind=='planet')
sh.open_album('альбом 2'); settle(.2); sh.go_back(); settle(.3); ok('«Назад» с альбома — в «Альбомы»', P()=='albums')
lib(); sh.open_playlist('Вечер'); settle(.3); sh.open_artist('Артист 1'); settle(.3); menu(); ok('артист из плейлиста не попадает в меню', P()=='albums')
lib(); ok('коллекция — плейлист', P()=='playlist' and sh._pl_name=='Вечер')
sh.go_back(); settle(.3); ok('«Назад» из плейлиста — коллекция, а не меню', P()=='collection')
sh.go_back(); settle(.3); ok('дальше назад — остаёмся в коллекции', P()=='collection' and lay.overlay.is_open())
sh.go_forward(); settle(.3); ok('«Вперёд» — плейлист', P()=='playlist')
lib(); ok('та же кнопка закрывает коллекцию', not lay.overlay.is_open())
sh.open_artist('Артист 2'); settle(.4); menu(); ok('артист, открытый с плеера, не меняет меню', P()=='albums')
lay.close_overlay(True); sh.open_artist('Артист 2'); settle(.4); sh.go_back(); settle(.6); ok('«Назад» с него — к плееру', not lay.overlay.is_open())
menu(); sh.open_artist('Артист 3'); settle(.3); lay.close_overlay(True); menu(); ok('артист из меню помнится в меню', P()=='artist' and sh.pages['artist'].name=='Артист 3')
menu(); ok('та же кнопка закрывает меню', not lay.overlay.is_open())
for a in ('settings','queue','net'):
    lay.toggle_page(a); settle(.3); menu(); ok(f'{a} → меню', lay.overlay.is_open() and lay.overlay.kind=='planet' and P()=='artist'); lib(); ok(f'{a} → коллекция', P()=='playlist')
print('ИТОГ', bad or 'всё ok'); sys.stdout.flush(); os._exit(1 if bad else 0)
