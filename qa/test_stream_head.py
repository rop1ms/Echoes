"""Saved track beginnings (stream_head): the local server plays them at once and joins the rest seamlessly.
The network is stubbed; HTTP between the test and the local server is real."""
import http.client
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlparse

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'app'))
import stream_core as S  # noqa: E402
import stream_head as H  # noqa: E402

SIZE = 900_000
DATA = bytes((i * 7 + i // 251) & 255 for i in range(SIZE))
PATH = 'stream:https://music.youtube.com/watch?v=abc'


def link(n=0, lmt='1', size=SIZE):
    return (f'https://rr1---sn-x.googlevideo.com/videoplayback?expire={int(time.time()) + 7200}&itag=140'
            f'&clen={size}&lmt={lmt}&mime=audio%2Fmp4&n={n}')


class Up:
    def __init__(self):
        self.calls, self.dead, self.drops, self.delay = [], set(), 0, 0

    def read(self, url, a, b, sink):
        self.calls.append((url, a, b))
        if url in self.dead:
            return 403
        if self.drops:
            self.drops -= 1
            sink(DATA[a:a + 1000])                              # cut in the middle of a chunk
            raise ConnectionError('reset')
        for i in range(a, b + 1, 16384):
            time.sleep(self.delay)
            sink(DATA[i:min(b + 1, i + 16384)])
        return 206


def get(url, rng=None):
    u = urlparse(url)
    c = http.client.HTTPConnection(u.hostname, u.port, timeout=15)
    c.request('GET', u.path, headers={'Range': rng} if rng else {})
    r = c.getresponse()
    try:
        body = r.read()
    except http.client.IncompleteRead as e:
        body = e.partial
    c.close()
    return r, body


class Heads(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.up, self.links = Up(), [link(0), link(1)]
        self.fresh = []
        self.store = H.HeadStore(self.dir)
        self.local = H.Local(self.store, self.link, self.up)
        self.addCleanup(self.local.close)
        self.gate = threading.Event()
        self.gate.set()

    def link(self, _path, fresh):
        self.gate.wait(10)
        self.fresh.append(fresh)
        if fresh:
            self.links.pop(0)
        return self.links[0] if self.links else ''

    def save(self):
        self.local.fetch_head(PATH, self.links[0])
        self.up.calls.clear()

    def test_whole_file_and_head_saved_on_the_way(self):
        r, body = get(self.local.url(PATH))
        self.assertEqual((r.status, body), (200, DATA))
        self.assertEqual(self.store.get(PATH)[1], DATA[:H.HEAD])

    def test_head_plays_before_the_link_is_known(self):
        self.save()
        self.gate.clear()                                       # link not ready yet
        u = urlparse(self.local.url(PATH))
        c = http.client.HTTPConnection(u.hostname, u.port, timeout=5)
        c.request('GET', u.path, headers={'Range': 'bytes=0-'})
        r = c.getresponse()
        first = r.read(H.HEAD)
        self.assertEqual((r.status, first, self.up.calls), (206, DATA[:H.HEAD], []))
        self.gate.set()
        self.assertEqual(first + r.read(), DATA, 'seam')
        c.close()

    def test_ranges(self):
        self.save()
        for a, b in ((0, 99), (H.HEAD - 10, H.HEAD + 10), (500_000, SIZE - 1)):
            r, body = get(self.local.url(PATH), f'bytes={a}-{b}')
            self.assertEqual((r.status, body), (206, DATA[a:b + 1]))
            self.assertEqual(r.getheader('Content-Range'), f'bytes {a}-{b}/{SIZE}')
        self.assertEqual(get(self.local.url(PATH), 'bytes=-5')[1], DATA[-5:])
        self.assertEqual(get(self.local.url(PATH), f'bytes={SIZE}-')[0].status, 416)

    def test_dead_link_and_dropped_connection_recover(self):
        self.save()
        self.up.dead.add(self.links[0])
        self.up.drops = 1
        self.assertEqual(get(self.local.url(PATH))[1], DATA)
        self.assertIn(True, self.fresh)

    def test_two_players_share_one_download(self):
        self.up.delay = 0.004
        url, out = self.local.url(PATH), []
        ts = [threading.Thread(target=lambda: out.append(get(url)[1])) for _ in range(2)]
        [x.start() for x in ts]
        [x.join(20) for x in ts]
        self.assertEqual(out, [DATA, DATA])
        starts = [c[1] for c in self.up.calls]
        self.assertEqual(len(starts), len(set(starts)), 'nothing downloaded twice')

    def test_warm_parts_are_used_by_the_player(self):
        self.local.warm(PATH, self.links[0])
        self.assertEqual(get(self.local.url(PATH))[1], DATA)
        starts = [c[1] for c in self.up.calls]
        self.assertEqual((starts[:2], len(starts)), ([0, H.CHUNKS[0]], len(set(starts))))

    def test_changed_file_is_never_glued(self):
        self.save()
        self.links = [link(5, lmt='2')]
        self.assertEqual(get(self.local.url(PATH))[1], DATA[:H.HEAD])
        self.assertFalse(self.store.has(PATH))

    def test_only_registered_tracks_with_the_secret(self):
        u = urlparse(self.local.url(PATH))
        base = f'http://{u.netloc}'
        key = u.path.split('/')[2]
        for bad in (f'/x/{key}', f'/{self.local.secret}/zzz', '/', '/https://example.com/a'):
            self.assertEqual(get(base + bad)[0].status, 404)
        self.assertEqual(u.hostname, '127.0.0.1')

    def test_limit_restart_and_corruption(self):
        st = H.HeadStore(self.dir / 'lim', limit=3 * (H.HEAD + 400))
        ident = H.identity(link())
        for i in range(4):
            st.put(f'stream:{i}', ident, DATA[:H.HEAD])
        self.assertEqual([st.has(f'stream:{i}') for i in range(4)], [False, True, True, True])
        st.get('stream:1')
        st.put('stream:5', ident, DATA[:H.HEAD])
        self.assertTrue(st.has('stream:1'), 'recently used stays')
        self.assertFalse(st.has('stream:2'))
        again = H.HeadStore(self.dir / 'lim')
        self.assertEqual(again.get('stream:5')[1], DATA[:H.HEAD])
        (self.dir / 'lim' / f"{H.HeadStore.key('stream:5')}.head").write_bytes(b'junk')
        self.assertIsNone(again.get('stream:5'))
        self.assertFalse(again.has('stream:5'))

    def test_other_hosts_play_directly(self):
        self.assertIsNone(H.identity('https://cf-hls-media.sndcdn.com/playlist.m3u8?clen=1&itag=1&lmt=1'))
        self.assertIsNone(H.identity('https://evilgooglevideo.com/a?clen=1&itag=1&lmt=1'))
        self.assertIsNone(H.identity('http://a.googlevideo.com/a?clen=1&itag=1&lmt=1'))


class Resolver(unittest.TestCase):
    def setUp(self):
        self.url = link()
        self.slow = threading.Event()
        for p in (patch.object(S, 'CACHE_FILE', Path(tempfile.mkdtemp()) / 'stream_cache.json'),
                  patch.object(H, 'system_proxy', lambda: self.proxy),
                  patch.object(S.StreamResolver, '_direct', staticmethod(lambda _p: (self.url, {'duration': 9})))):
            p.start()
            self.addCleanup(p.stop)
        self.proxy = False
        self.r = S.StreamResolver()
        self.r.local._up = Up()
        self.addCleanup(self.r.local.close)
        for pool in (self.r.pool, self.r.urgent, self.r.covers):
            self.addCleanup(pool.shutdown, cancel_futures=True)

    def resolve(self, track, **k):
        ev = threading.Event()
        self.r.resolve(track, lambda *_: ev.set(), **k)
        self.assertTrue(ev.wait(5))

    def test_prefetched_track_is_ready_after_its_link_expires(self):
        t = {'path': PATH, 'url': PATH[7:]}
        self.r.prefetch(t)
        end = time.monotonic() + 5
        while not self.r.heads.has(PATH) and time.monotonic() < end:
            time.sleep(0.01)
        self.r.forget(PATH)
        self.assertIsNone(self.r.cached(PATH))
        self.assertTrue(self.r.ready(PATH))
        self.assertEqual(get(self.r.play_url(PATH))[1], DATA)   # the server asks for a new link itself
        self.r.forget(PATH)
        self.proxy = True
        self.assertFalse(self.r.ready(PATH), 'system proxy: the old way')

    def test_proxy_and_other_hosts_use_the_direct_link(self):
        self.proxy = True
        self.resolve({'path': PATH, 'url': PATH[7:]}, urgent=True)
        self.assertEqual(self.r.play_url(PATH), self.url)
        self.proxy, self.url = False, 'https://cdn.example/a.mp3'
        self.r.forget(PATH)
        self.resolve({'path': PATH, 'url': PATH[7:]}, urgent=True)
        self.assertEqual(self.r.play_url(PATH), self.url)

    def test_cover_does_not_hold_the_sound(self):
        import artist_net
        seen, done = [], threading.Event()
        self.r.on_cover = lambda p: (seen.append(p), done.set())
        with patch.object(artist_net, 'cached_image', lambda _u: ''), \
                patch.object(artist_net, 'image', lambda _u: self.slow.wait(5) and 'c.jpg'):
            t0 = time.perf_counter()
            self.resolve({'path': PATH, 'url': PATH[7:], 'thumb_url': 'https://i/x.jpg'}, urgent=True)
            self.assertLess(time.perf_counter() - t0, 1)
            self.slow.set()
            self.assertTrue(done.wait(5))
        self.assertEqual((seen, self.r.info(PATH)['cover']), ([PATH], 'c.jpg'))


if __name__ == '__main__':
    unittest.main()
