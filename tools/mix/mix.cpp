// Режим «Микс»: две (и больше, при быстрых переключениях) деки -> сведение -> лимитер.
//
//   ffmpeg (свой процесс на деку) -> кольцо -> растяжение темпа -> громкость трека -> EQ -> фильтр -> кривая -> сумма
//   -> 10-полосный эквалайзер плеера -> лимитер -1 dBTP -> очередь деки основного микшера (echoes_audio.dll)
//
// Всё сведение идёт в отдельном рабочем потоке с запасом ~0.2 с и считается в сэмплах. Колбэк звуковой карты — прежний
// (echoes_audio.dll): в нём нет ни блокировок, ни памяти, ни файлов. Офлайн-рендер (mx_render) — тот же produce().
#define WIN32_LEAN_AND_MEAN
#define NOMINMAX
#define _USE_MATH_DEFINES
#include <windows.h>
#include <algorithm>
#include <atomic>
#include <cmath>
#include <condition_variable>
#include <cstdint>
#include <cstring>
#include <memory>
#include <mutex>
#include <string>
#include <thread>
#include <vector>
#include "signalsmith-stretch.h"

#define API extern "C" __declspec(dllexport)
constexpr int SR = 48000, BLOCK = 480, SUB = 32;
constexpr int64_t RING = 1 << 19, HIST = 1 << 15;          // 10.9 с на деку; хвост истории — для стыка «растянутый -> родной»
constexpr int64_t LEAD = 9600;                              // держим в очереди вывода 0.2 с

// ---------------------------------------------------------------- декодер
struct Decoder {
    std::vector<float> ring;                                // стерео
    std::mutex mu; std::condition_variable cv;
    int64_t first = 0, wr = 0, rd = 0;                      // номера кадров исходника (48 кГц)
    bool eof = false, failed = false, quit = false;
    int64_t skip = 0;
    HANDLE proc = nullptr, job = nullptr;                   // job — ffmpeg вместе со всеми, кого он запустил
    std::wstring cmd;
    std::thread th;
    Decoder(const wchar_t* c, int64_t discard, int64_t start) : ring(RING * 2), first(start), wr(start), rd(start),
        skip(discard), cmd(c) { th = std::thread([this] { run(); }); }
    ~Decoder() {
        { std::lock_guard<std::mutex> l(mu); quit = true; kill(); }
        cv.notify_all();
        if (th.joinable()) th.join();
    }
    // ffmpeg из PATH бывает прослойкой (winget, choco, pip): убитая, она бросала настоящий ffmpeg с нашей трубой,
    // ReadFile ждал вечно, а с ним — остановка звука и весь плеер. Задание закрывает всю семью. Под mu.
    void kill() { if (job) TerminateJobObject(job, 1); if (proc) TerminateProcess(proc, 1); }
    void finish(bool bad) { std::lock_guard<std::mutex> l(mu); eof = true; failed = bad && wr == first; cv.notify_all(); }
    void run() {
        SECURITY_ATTRIBUTES sa{sizeof sa, nullptr, TRUE};
        HANDLE r = nullptr, w = nullptr;
        if (!CreatePipe(&r, &w, &sa, 1 << 16)) return finish(true);
        SetHandleInformation(r, HANDLE_FLAG_INHERIT, 0);
        HANDLE nul = CreateFileW(L"NUL", GENERIC_READ | GENERIC_WRITE, FILE_SHARE_READ | FILE_SHARE_WRITE, &sa, OPEN_EXISTING, 0, nullptr);
        // наследуются только эти две ручки: иначе конец трубы утёк бы в другой процесс и конец файла не пришёл бы
        SIZE_T sz = 0; InitializeProcThreadAttributeList(nullptr, 1, 0, &sz);
        std::vector<char> mem(sz); auto* al = reinterpret_cast<LPPROC_THREAD_ATTRIBUTE_LIST>(mem.data());
        InitializeProcThreadAttributeList(al, 1, 0, &sz);
        HANDLE inh[2] = {w, nul};
        UpdateProcThreadAttribute(al, 0, PROC_THREAD_ATTRIBUTE_HANDLE_LIST, inh, sizeof inh, nullptr, nullptr);
        STARTUPINFOEXW si{}; si.StartupInfo.cb = sizeof si; si.StartupInfo.dwFlags = STARTF_USESTDHANDLES;
        si.StartupInfo.hStdInput = nul; si.StartupInfo.hStdOutput = w; si.StartupInfo.hStdError = nul; si.lpAttributeList = al;
        PROCESS_INFORMATION pi{};
        std::vector<wchar_t> line(cmd.begin(), cmd.end()); line.push_back(0);
        BOOL ok = CreateProcessW(nullptr, line.data(), nullptr, nullptr, TRUE, CREATE_NO_WINDOW | CREATE_SUSPENDED | EXTENDED_STARTUPINFO_PRESENT,
                                 nullptr, nullptr, &si.StartupInfo, &pi);
        DeleteProcThreadAttributeList(al); CloseHandle(w); CloseHandle(nul);
        if (!ok) { CloseHandle(r); return finish(true); }
        HANDLE j = CreateJobObjectW(nullptr, nullptr);
        if (j) {
            JOBOBJECT_EXTENDED_LIMIT_INFORMATION li{}; li.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE;
            SetInformationJobObject(j, JobObjectExtendedLimitInformation, &li, sizeof li);
            if (!AssignProcessToJobObject(j, pi.hProcess)) { CloseHandle(j); j = nullptr; }
        }
        { std::lock_guard<std::mutex> l(mu); proc = pi.hProcess; job = j; if (quit) kill(); }
        ResumeThread(pi.hThread); CloseHandle(pi.hThread);
        std::vector<float> buf(8192); size_t have = 0;       // байты, остаток неполного кадра
        for (;;) {
            DWORD got = 0;
            if (!ReadFile(r, reinterpret_cast<char*>(buf.data()) + have, DWORD(buf.size() * 4 - have), &got, nullptr) || !got) break;
            have += got; int64_t frames = int64_t(have / 8), at = 0;
            int64_t d = std::min(skip, frames); skip -= d; at = d;
            std::unique_lock<std::mutex> l(mu);
            while (at < frames && !quit) {
                int64_t room = RING - HIST - (wr - rd);
                if (room <= 0) { cv.wait(l); continue; }
                int64_t n = std::min(room, frames - at);
                for (int64_t i = 0; i < n; ++i) {
                    int64_t k = ((wr + i) & (RING - 1)) * 2;
                    float a = buf[(at + i) * 2], b = buf[(at + i) * 2 + 1];
                    ring[k] = std::isfinite(a) ? a : 0.f; ring[k + 1] = std::isfinite(b) ? b : 0.f;
                }
                wr += n; at += n;
            }
            cv.notify_all();
            if (quit) break;
            size_t used = size_t(frames) * 8; std::memmove(buf.data(), reinterpret_cast<char*>(buf.data()) + used, have - used); have -= used;
        }
        CloseHandle(r);
        { std::lock_guard<std::mutex> l(mu); kill(); CloseHandle(proc); proc = nullptr; if (job) CloseHandle(job); job = nullptr; }
        finish(true);
    }
    bool has(int64_t end) { std::lock_guard<std::mutex> l(mu); return eof || wr >= end; }
    int64_t total() { std::lock_guard<std::mutex> l(mu); return eof ? wr : INT64_MAX; }
    int64_t written() { std::lock_guard<std::mutex> l(mu); return wr; }
    // скопировать [from, from+n); чего нет (до начала / после конца) — тишина
    void copy(int64_t from, int n, float* L, float* R) {
        std::lock_guard<std::mutex> l(mu);
        for (int i = 0; i < n; ++i) {
            int64_t f = from + i;
            if (f < first || f >= wr || f < wr - RING) { L[i] = R[i] = 0; continue; }
            int64_t k = (f & (RING - 1)) * 2; L[i] = ring[k]; R[i] = ring[k + 1];
        }
    }
    void release(int64_t upto) { std::lock_guard<std::mutex> l(mu); if (upto > rd) { rd = std::min(upto, wr); cv.notify_all(); } }
};

// ---------------------------------------------------------------- фильтры (Cytomic SVF: спокойно терпят движение ручек)
struct Svf {
    float a1 = 1, a2 = 0, a3 = 0, m0 = 1, m1 = 0, m2 = 0, s1[2]{}, s2[2]{};
    void coef(float g, float k) { a1 = 1 / (1 + g * (g + k)); a2 = g * a1; a3 = g * a2; }
    static float tg(float f) { return std::tan(float(M_PI) * std::min(f, 21500.f) / SR); }
    void lowShelf(float f, float gain) { float A = std::sqrt(gain), k = 1.4142f; coef(tg(f) / std::sqrt(A), k); m0 = 1; m1 = k * (A - 1); m2 = A * A - 1; }
    void highShelf(float f, float gain) { float A = std::sqrt(gain), k = 1.4142f; coef(tg(f) * std::sqrt(A), k); m0 = A * A; m1 = k * (1 - A) * A; m2 = 1 - A * A; }
    void bell(float f, float gain, float q) { float A = std::sqrt(gain), k = 1 / (q * A); coef(tg(f), k); m0 = 1; m1 = k * (A * A - 1); m2 = 0; }
    void lowPass(float f) { coef(tg(f), 1.2f); m0 = 0; m1 = 0; m2 = 1; }
    void highPass(float f) { float k = 1.2f; coef(tg(f), k); m0 = 1; m1 = -k; m2 = -1; }
    float run(float x, int c) {
        float v3 = x - s2[c], v1 = a1 * s1[c] + a2 * v3, v2 = s2[c] + a2 * s1[c] + a3 * v3;
        s1[c] = 2 * v1 - s1[c]; s2[c] = 2 * v2 - s2[c];
        return m0 * x + m1 * v1 + m2 * v2;
    }
    void clear() { s1[0] = s1[1] = s2[0] = s2[1] = 0; }
};

struct Knot { double out, src; };                           // секунды от старта деки -> секунды исходника
struct Curve {
    std::vector<std::pair<double, double>> p; double dflt = 1;
    double at(double t) const {
        if (p.empty()) return dflt;
        if (t <= p.front().first) return p.front().second;
        for (size_t i = 1; i < p.size(); ++i) if (t < p[i].first) {
            double w = p[i].first - p[i - 1].first;
            return w <= 1e-12 ? p[i].second : p[i - 1].second + (p[i].second - p[i - 1].second) * (t - p[i - 1].first) / w;
        }
        return p.back().second;
    }
};
enum { VOL, LOW, MID, HIGH, FILT, NPAR };

struct DeckDesc {                                           // совпадает с mix_engine.py
    int id, knots; double start, skip, gain, rate; const wchar_t* cmd; const double* knot;
};
struct TransDesc {
    double trigger, length, elapsed, handoff;               // секунды; trigger < 0 — «когда A кончится»; gap — начало может быть позже конца A (между ними тишина)
    int micro, gap; const double* curves; const int* counts; // counts[10]: vol..filter для A, затем для B; точки (t, v) подряд
};

struct Voice {
    int id; double start, rate; float gain, gainT;
    std::vector<Knot> warp;
    std::unique_ptr<Decoder> dec;
    using Stretch = signalsmith::stretch::SignalsmithStretch<float>;
    std::unique_ptr<Stretch> st;
    int64_t out = 0, cursor = 0, bypassAt = -1, base = 0;   // out — сколько кадров выдано от начала деки
    bool primed = false; int xfade = 0;
    float par[NPAR]{1, 1, 1, 1, 0}, prm[NPAR]{1, 1, 1, 1, 0};
    Svf lo, hi, fl; float wet = 0; bool fxOn = false;
    int kill = 0, killN = 0, fadeIn = 0, fadeN = 0;
    std::vector<float> a, b;                                // рабочие буферы
    static constexpr int XF = 1440;
    explicit Voice(const DeckDesc& d) : id(d.id), start(d.start), rate(d.rate), gain(float(d.gain)), gainT(gain) {
        for (int i = 0; i < d.knots; ++i) warp.push_back({d.knot[i * 2], d.knot[i * 2 + 1]});
        base = llround(start * SR); cursor = base;
        dec = std::make_unique<Decoder>(d.cmd, std::max<int64_t>(0, llround(d.skip * SR)), std::max<int64_t>(0, base));   // start < 0 — сначала тишина
        if (stretched()) { st = std::make_unique<Stretch>(1234); st->presetDefault(2, float(SR)); }
        else bypassAt = 0;
        a.resize(1 << 16); b.resize(1 << 16);
    }
    bool stretched() const { return !warp.empty() || std::abs(rate - 1) > 1e-9; }
    double srcSec(double o) const {                         // секунда исходника на o-й секунде деки
        if (warp.empty()) return start + o * rate;
        if (o <= warp.front().out) return warp.front().src + (o - warp.front().out) * (warp.size() > 1 ? slope(1) : rate);
        for (size_t i = 1; i < warp.size(); ++i) if (o < warp[i].out) return warp[i - 1].src + (o - warp[i - 1].out) * slope(i);
        return warp.back().src + (o - warp.back().out) * rate;
    }
    double slope(size_t i) const { double w = warp[i].out - warp[i - 1].out; return w > 1e-9 ? (warp[i].src - warp[i - 1].src) / w : rate; }
    double outSec(double s) const {                         // обратное
        if (warp.empty()) return (s - start) / rate;
        for (size_t i = 1; i < warp.size(); ++i) if (s < warp[i].src) return warp[i - 1].out + (s - warp[i - 1].src) / slope(i);
        return warp.back().out + (s - warp.back().src) / rate;
    }
    double pos() const { return bypassAt >= 0 ? double(base + (out - bypassAt)) / SR : srcSec(double(out) / SR); }
    int64_t framesTo(double sec) const {                    // сколько выходных кадров до секунды исходника
        if (bypassAt >= 0) return llround(sec * SR) - (base + out - bypassAt);
        return llround(outSec(sec) * SR) - out;
    }
    int64_t need(int n) const {                             // до какого кадра исходника нужны данные
        if (bypassAt >= 0 && !xfade) return base + out - bypassAt + n;
        return llround(srcSec(double(out + n + st->outputLatency()) / SR) * SR) + st->inputLatency() + 2;
    }
    bool ready(int n) const { return dec->has(need(n)); }
    bool buffered(double sec) const { return dec->has(std::max<int64_t>(0, need(1)) + int64_t(sec * SR)); }
    // догоняем: дека вступит с o-го кадра — лишнее начало не храним; true, когда данные для старта уже есть
    bool readyAt(int64_t o, double sec) {
        int64_t k = out; out = o; int64_t to = std::max<int64_t>(0, need(1)) + int64_t(sec * SR), from = llround(srcSec(double(o) / SR) * SR) - SR / 4; out = k;
        if (o > 0) dec->release(from);
        return dec->has(to);
    }
    bool ended() const { int64_t t = dec->total(); return t != INT64_MAX && llround(pos() * SR) >= t; }
    int64_t left() const { int64_t t = dec->total(); return t == INT64_MAX ? INT64_MAX : std::max<int64_t>(0, framesTo(double(t) / SR)); }
    void skipTo(int64_t o) { out = o; primed = false; if (bypassAt == 0) base = llround(start * SR), out = o; }
    void prime() {
        primed = true; if (!st) return;
        int64_t s = llround(srcSec(double(out) / SR) * SR), e = llround(srcSec(double(out + st->outputLatency()) / SR) * SR) + st->inputLatency();
        int n = int(std::max<int64_t>(1, e - s)); if (int(a.size()) < n) { a.resize(n); b.resize(n); }
        dec->copy(s, n, a.data(), b.data()); float* in[2] = {a.data(), b.data()};
        st->outputSeek(in, n); cursor = s + n;
    }
    void raw(float* L, float* R, int n) {                   // звук деки до обработки
        if (!primed) prime();
        if (st && (bypassAt < 0 || xfade)) {
            int64_t e = llround(srcSec(double(out + n + st->outputLatency()) / SR) * SR) + st->inputLatency();
            int m = int(std::clamp<int64_t>(e - cursor, 0, int64_t(a.size())));
            dec->copy(cursor, m, a.data(), b.data()); float* in[2] = {a.data(), b.data()}; float* o[2] = {L, R};
            st->process(in, m, o, n); cursor += m;
        }
        if (bypassAt < 0 && std::abs(rate - 1) < 1e-9 && !warp.empty() && double(out) / SR >= warp.back().out) {
            base = llround(srcSec(double(out) / SR) * SR); bypassAt = out; xfade = XF;    // темп снова родной — уходим в обход
        }
        if (bypassAt >= 0) {
            int64_t f = base + out - bypassAt;
            if (!xfade) { dec->copy(f, n, L, R); if (st) st.reset(); }
            else {
                dec->copy(f, n, a.data(), b.data());
                for (int i = 0; i < n; ++i) {
                    float t = xfade > 0 ? 1.f - float(xfade) / XF : 1.f;
                    L[i] += (a[i] - L[i]) * t; R[i] += (b[i] - R[i]) * t; if (xfade > 0) --xfade;
                }
            }
        }
        out += n;
        dec->release(std::min<int64_t>(bypassAt >= 0 ? base + out - bypassAt : INT64_MAX, st ? cursor - 256 : INT64_MAX));
    }
    static float cut(float v) { return v * v * (3 - 2 * v); }
    void render(float* mix, int n) {
        float L[BLOCK], R[BLOCK]; raw(L, R, n);
        for (int at = 0; at < n; at += SUB) {
            int m = std::min(SUB, n - at);
            bool fx = false;
            float v0 = prm[VOL]; prm[VOL] = par[VOL];
            for (int k = LOW; k < NPAR; ++k) {
                float id0 = k == FILT ? 0.f : 1.f;
                prm[k] += (par[k] - prm[k]) * .35f; if (std::abs(par[k] - prm[k]) < 1e-4f) prm[k] = par[k];
                if (prm[k] != id0) fx = true;
            }
            float wt = std::min(1.f, std::abs(prm[FILT]) / .03f);
            if (fx || fxOn) {
                if (!fxOn) { lo.clear(); hi.clear(); fl.clear(); }
                float g[3]; for (int k = 0; k < 3; ++k) g[k] = std::clamp(prm[LOW + k], .004f, 4.f);
                lo.lowShelf(200, std::clamp(g[0] / g[1], .004f, 250.f)); hi.highShelf(2500, std::clamp(g[2] / g[1], .004f, 250.f));
                float f = prm[FILT]; if (f > 0) fl.highPass(20.f * std::pow(1000.f, f)); else if (f < 0) fl.lowPass(20000.f * std::pow(1000.f, f));
                for (int i = at; i < at + m; ++i) {
                    float w = wet + (wt - wet) * float(i - at + 1) / m;
                    float x = hi.run(lo.run(L[i], 0), 0) * g[1], y = hi.run(lo.run(R[i], 1), 1) * g[1];
                    float p = fl.run(x, 0), q = fl.run(y, 1);
                    L[i] = x + (p - x) * w; R[i] = y + (q - y) * w;
                }
                wet = wt;
                fxOn = fx;                                   // ручки вернулись в ноль: полки прозрачны, выходим без щелчка
            }
            for (int i = at; i < at + m; ++i) {
                gain += (gainT - gain) * .0005f; if (std::abs(gainT - gain) < 1e-5f) gain = gainT;
                float v = (v0 + (prm[VOL] - v0) * float(i - at + 1) / m) * gain;
                if (fadeIn) { v *= float(std::sin(M_PI_2 * (1. - double(fadeIn) / fadeN))); --fadeIn; }
                if (killN) { v *= kill > 0 ? float(std::sin(M_PI_2 * double(kill) / killN)) : 0.f; if (kill > 0) --kill; }
                mix[i * 2] += L[i] * v; mix[i * 2 + 1] += R[i] * v;
            }
        }
    }
};

// ---------------------------------------------------------------- лимитер: упреждение 2 мс, пик с передискретизацией ×4
struct Limiter {
    static constexpr int LA = 96, HOLD = 116, BOX = 64, TAPS = 24;
    float fir[4][TAPS]{}, hist[2][TAPS]{}, d[LA][2]{}, need[HOLD], box[BOX]; int hp = 0, dp = 0, np = 0, bp = 0;
    double sum = BOX; float m = 1; static constexpr float CEIL = .865f;
    Limiter() {
        std::fill(need, need + HOLD, 1.f); std::fill(box, box + BOX, 1.f);
        for (int p = 0; p < 4; ++p) {
            double s = 0;
            for (int t = 0; t < TAPS; ++t) {
                double x = t - (TAPS / 2) + p / 4., sc = std::abs(x) < 1e-9 ? 1 : std::sin(M_PI * x) / (M_PI * x);
                double w = .5 + .5 * std::cos(M_PI * std::clamp(x / (TAPS / 2. + .5), -1., 1.)); fir[p][t] = float(sc * w); s += sc * w;
            }
            for (auto& v : fir[p]) v = float(v / s);
        }
    }
    void run(float* x, int n) {
        const float rel = 1.f - std::exp(-1.f / (.12f * SR));
        for (int i = 0; i < n; ++i) {
            float tp = 0;
            for (int c = 0; c < 2; ++c) {
                hist[c][hp] = x[i * 2 + c]; tp = std::max(tp, std::abs(x[i * 2 + c]));
                for (int p = 1; p < 4; ++p) { float s = 0; for (int t = 0, k = hp; t < TAPS; ++t) { s += fir[p][t] * hist[c][k]; k = k ? k - 1 : TAPS - 1; } tp = std::max(tp, std::abs(s)); }
            }
            hp = (hp + 1) % TAPS;
            need[np] = tp > CEIL ? CEIL / tp : 1.f; np = (np + 1) % HOLD;
            float lowest = *std::min_element(need, need + HOLD);
            m = std::min(lowest, m + (1 - m) * rel);
            sum += m - box[bp]; box[bp] = m; bp = (bp + 1) % BOX;
            float g = std::min(1.f, float(sum / BOX));
            float l = d[dp][0], r = d[dp][1]; d[dp][0] = x[i * 2]; d[dp][1] = x[i * 2 + 1]; dp = (dp + 1) % LA;
            x[i * 2] = l * g; x[i * 2 + 1] = r * g;
        }
    }
};

struct Host {                                               // функции echoes_audio.dll
    void (*play)(void*, const void*, unsigned, int64_t); void (*info)(void*, double*); void (*reset)(void*);
    void (*anchor)(void*, double, int); int64_t (*clock)(); void* deck;
};
struct Mark { int64_t at; int id, other; double src, osrc, rate, t; };   // что звучит с этого выходного кадра

struct Engine {
    Host h{}; bool offline; std::mutex mu; std::thread th; std::atomic<bool> quit{false};
    std::vector<std::unique_ptr<Voice>> old;                // затухающие
    std::unique_ptr<Voice> cur, nxt, jump; double jumpFade = 0;
    TransDesc tr{}; std::vector<Curve> ca, cb; bool on = false; int64_t tn = 0, tp = 0;
    std::vector<std::unique_ptr<Voice>> trash;
    Limiter lim; Svf eq[10]; bool eqOn = false;
    int64_t made = 0, endAt = -1; int warm = Limiter::LA, tail = 0, failed = -1, late = 0, starts = 0;
    std::vector<Mark> marks = std::vector<Mark>(4096); int64_t nm = 0;
    explicit Engine(bool off) : offline(off) { ca.resize(NPAR); cb.resize(NPAR); }
    void run() { th = std::thread([this] { SetThreadPriority(GetCurrentThread(), THREAD_PRIORITY_HIGHEST); loop(); }); }
    ~Engine() { quit = true; if (th.joinable()) th.join(); }
    void loop() {
        std::vector<float> buf(BLOCK * 2);
        while (!quit) {
            int n = 0; std::vector<std::unique_ptr<Voice>> dead;
            {
                std::lock_guard<std::mutex> l(mu); double inf[10]{}; h.info(h.deck, inf);
                if (inf[8] < LEAD) { n = produce(buf.data()); if (n) h.play(h.deck, buf.data(), n, h.clock()); }
                dead.swap(trash);
            }
            dead.clear();                                    // закрытие ffmpeg — вне блокировки
            if (!n) Sleep(4);
        }
    }
    void bin(std::unique_ptr<Voice>& v) { if (v) trash.push_back(std::move(v)); }
    void params(double t) {
        if (cur) for (int k = 0; k < NPAR; ++k) cur->par[k] = float(ca[k].at(t));
        if (nxt) for (int k = 0; k < NPAR; ++k) nxt->par[k] = float(cb[k].at(t));
    }
    static void neutral(Voice* v) { for (int k = 0; k < NPAR; ++k) v->par[k] = k == FILT ? 0.f : 1.f; }
    void mark(int64_t at) {
        Voice* m = cur.get(); Voice* o = nullptr; double t = -1;
        if (on) { t = tn ? double(tp) / double(tn) : 1; o = nxt.get(); if (t >= tr.handoff - 1e-9 && nxt) std::swap(m, o); }
        if (!m) return;
        marks[nm++ % marks.size()] = {at, m->id, o ? o->id : -1, m->pos(), o ? o->pos() : 0, m->bypassAt >= 0 ? 1. : m->srcSec(double(m->out) / SR + .5) * 2 - m->pos() * 2, t};
    }
    void begin(int64_t lateBy) {                             // начало перехода ровно на этом кадре
        tn = std::max<int64_t>(tr.micro ? 240 : 0, llround(tr.length * SR)); tp = llround(tr.elapsed * SR) + lateBy;
        if (tp > 0) nxt->skipTo(tp);                         // дека открылась поздно / перемотали внутрь — догоняем по карте битов
        on = true; double t = tn ? std::min(1., double(tp) / double(tn)) : 1; params(t);
        for (int k = 0; k < NPAR; ++k) nxt->prm[k] = nxt->par[k];
        ++starts;
    }
    void finish() { bin(cur); cur = std::move(nxt); neutral(cur.get()); on = false; }
    // один блок; 0 — играть нечего или данные ещё не пришли
    int produce(float* buf) {
        std::memset(buf, 0, BLOCK * 2 * sizeof(float));
        if (jump && (jump->buffered(.25) || (!cur && jump->buffered(.05)))) {
            int64_t f = std::max<int64_t>(48, llround(jumpFade * SR));
            auto drop = [&](std::unique_ptr<Voice>& v, bool sounding) { if (!v) return; if (sounding) { v->kill = v->killN = int(f); old.push_back(std::move(v)); } else bin(v); };
            drop(cur, true); if (on) { drop(nxt, true); on = false; }
            if (jump->dec->failed) { failed = jump->id; bin(jump); }
            else { cur = std::move(jump); cur->fadeIn = cur->fadeN = int(f); endAt = -1; }
        }
        if (!cur && old.empty()) { if (tail > 0) { lim.run(buf, BLOCK); tail -= BLOCK; return emit(BLOCK, buf); } return 0; }
        // хватает ли данных всем, кто звучит
        if (cur && !cur->ready(BLOCK)) return 0;
        for (auto& v : old) if (!v->ready(BLOCK)) return 0;
        if (nxt) {
            if (nxt->dec->failed) { failed = nxt->id; bin(nxt); if (on) { on = false; neutral(cur.get()); } }
            else if (on && !nxt->ready(BLOCK)) return 0;
            else if (offline && !nxt->buffered(.5)) return 0;
        }
        int at = 0;
        while (at < BLOCK) {
            int n = BLOCK - at;
            if (cur && !on && nxt) {
                int64_t end = cur->left(), wait = tr.trigger < 0 ? end : tr.gap ? cur->framesTo(tr.trigger) : std::min(end, cur->framesTo(tr.trigger));
                bool plain = end <= 0 && !tr.gap;                       // A кончился раньше: B просто вступает
                if (wait <= 0) {
                    if (nxt->readyAt(plain ? 0 : llround(tr.elapsed * SR) - wait, .3)) {
                        if (plain && tr.trigger >= 0 && tr.length > 0) { finish(); continue; }
                        if (tr.trigger < 0) { finish(); continue; }
                        int64_t lt = -wait; if (lt > SR / 50) ++late;
                        begin(lt); if (tp >= tn && tn > 0) { finish(); } else if (!tn) finish();
                        continue;
                    }
                    if (plain) break;
                    n = std::min<int64_t>(n, SUB);
                } else n = int(std::min<int64_t>(n, wait));
            } else if (cur && !on) { int64_t end = cur->left(); if (end <= 0) { if (endAt < 0) endAt = made + at; bin(cur); tail = 960; break; } n = int(std::min<int64_t>(n, end)); }
            mark(made + at);
            if (on) {
                n = int(std::min<int64_t>({n, SUB, tn - tp}));  // кривые — шагом 0.7 мс
                params(double(tp + n) / double(tn));
            }
            for (auto& v : old) v->render(buf + at * 2, n);
            if (cur) cur->render(buf + at * 2, n);
            if (on) { nxt->render(buf + at * 2, n); tp += n; if (tp >= tn) finish(); }
            at += n;
        }
        for (size_t i = 0; i < old.size();) if (old[i]->kill <= 0) { trash.push_back(std::move(old[i])); old.erase(old.begin() + i); } else ++i;
        if (eqOn) for (int i = 0; i < BLOCK; ++i) for (int c = 0; c < 2; ++c) { float x = buf[i * 2 + c]; for (auto& f : eq) x = f.run(x, c); buf[i * 2 + c] = x; }
        lim.run(buf, BLOCK);
        return emit(BLOCK, buf);
    }
    int emit(int n, float* buf) {                            // задержку лимитера убираем из начала, чтобы счёт был точным
        made += n;
        if (warm > 0) { int w = std::min(warm, n); std::memmove(buf, buf + w * 2, size_t(n - w) * 8); warm -= w; return n - w; }
        return n;
    }
    void setTrans(const TransDesc* t) {
        tr = *t; const double* p = t->curves;
        for (int k = 0; k < 2 * NPAR; ++k) {
            Curve& c = (k < NPAR ? ca : cb)[k % NPAR]; c.p.clear(); c.dflt = k % NPAR == FILT ? 0 : 1;
            for (int i = 0; i < t->counts[k]; ++i, p += 2) c.p.push_back({p[0], p[1]});
        }
    }
};

API int mx_version() { return 1; }
API void* mx_create(const Host* h, int offline) { try { auto* e = new Engine(offline != 0); if (h) e->h = *h; if (!offline) e->run(); return e; } catch (...) { return nullptr; } }
API void mx_destroy(void* p) { delete static_cast<Engine*>(p); }
API void mx_stop(void* p) {
    auto* e = static_cast<Engine*>(p); std::vector<std::unique_ptr<Voice>> dead;
    { std::lock_guard<std::mutex> l(e->mu);
      e->bin(e->cur); e->bin(e->nxt); e->bin(e->jump); for (auto& v : e->old) e->trash.push_back(std::move(v)); e->old.clear();
      e->on = false; e->endAt = -1; e->made = 0; e->nm = 0; e->tail = 0; e->warm = Limiter::LA; e->lim = Limiter(); e->failed = -1;
      if (!e->offline) { e->h.reset(e->h.deck); e->h.anchor(e->h.deck, 0, 0); }
      dead.swap(e->trash); }
}
// жёсткий старт (до этого mx_stop) и мгновенный переход «новая дека, как только готова» — одно и то же
API int mx_jump(void* p, const DeckDesc* d, double fade) {
    auto* e = static_cast<Engine*>(p); std::unique_ptr<Voice> v; try { v = std::make_unique<Voice>(*d); } catch (...) { return 0; }
    std::lock_guard<std::mutex> l(e->mu); e->bin(e->jump); if (!e->on) e->bin(e->nxt); e->jump = std::move(v); e->jumpFade = fade; return 1;
}
API int mx_next(void* p, const DeckDesc* d, const TransDesc* t) {
    auto* e = static_cast<Engine*>(p); std::unique_ptr<Voice> v; try { v = std::make_unique<Voice>(*d); } catch (...) { return 0; }
    std::lock_guard<std::mutex> l(e->mu); if (e->on) { e->bin(v); return 0; }   // переход уже идёт — менять поздно
    e->bin(e->nxt); e->nxt = std::move(v); e->setTrans(t); return 1;
}
API int mx_clear_next(void* p) { auto* e = static_cast<Engine*>(p); std::lock_guard<std::mutex> l(e->mu); if (e->on) return 0; e->bin(e->nxt); return 1; }
API void mx_gain(void* p, int id, double g) {
    auto* e = static_cast<Engine*>(p); std::lock_guard<std::mutex> l(e->mu);
    for (Voice* v : {e->cur.get(), e->nxt.get(), e->jump.get()}) if (v && v->id == id) v->gainT = float(g);
}
API void mx_eq(void* p, const float* db) {
    auto* e = static_cast<Engine*>(p); std::lock_guard<std::mutex> l(e->mu); static const float f[10] = {31, 62, 125, 250, 500, 1000, 2000, 4000, 8000, 16000};
    bool any = false; for (int i = 0; i < 10; ++i) { any = any || std::abs(db[i]) > .05f; e->eq[i].bell(f[i], std::pow(10.f, db[i] / 20), 1.4f); }
    if (any && !e->eqOn) for (auto& b : e->eq) b.clear();
    e->eqOn = any;
}
// что слышно на выходном кадре heard: [есть, id, секунда, темп, t перехода или -1, id второй деки, её секунда]
API void mx_where(void* p, double heard, double* o) {
    auto* e = static_cast<Engine*>(p); std::lock_guard<std::mutex> l(e->mu); o[0] = 0; if (!e->nm) return;
    int64_t n = int64_t(e->marks.size()), lo = std::max<int64_t>(0, e->nm - n), hi = e->nm - 1, h = int64_t(heard);
    while (lo < hi) { int64_t m = (lo + hi + 1) / 2; if (e->marks[m % n].at <= h) lo = m; else hi = m - 1; }
    const Mark& m = e->marks[lo % n]; double dt = std::max(0., heard - double(m.at)) / SR; if (lo == e->nm - 1) dt = std::min(dt, .02);
    o[0] = 1; o[1] = m.id; o[2] = m.src + dt * m.rate; o[3] = m.rate; o[4] = m.t; o[5] = m.other; o[6] = m.osrc + dt;
}
// [сделано кадров, конец (или -1), сбойный id, опозданий, звучит дека, следующая готова, идёт переход, id играющей, переключение ждёт, переходов]
API void mx_status(void* p, double* o) {
    auto* e = static_cast<Engine*>(p); std::lock_guard<std::mutex> l(e->mu);
    o[0] = double(e->made); o[1] = double(e->endAt); o[2] = e->failed; o[3] = e->late; o[4] = e->cur != nullptr;
    o[5] = e->nxt && e->nxt->buffered(.3); o[6] = e->on; o[7] = e->cur ? e->cur->id : -1; o[8] = e->jump != nullptr; o[9] = e->starts; e->failed = -1;
}
// офлайн: сколько кадров записано; меньше запрошенного — конец
API int mx_render(void* p, float* out, int frames) {
    auto* e = static_cast<Engine*>(p); int got = 0; std::vector<float> buf(BLOCK * 2); int idle = 0;
    while (got + BLOCK <= frames) {
        int n; { std::lock_guard<std::mutex> l(e->mu); n = e->produce(buf.data()); if (!n && !e->cur && !e->jump && e->old.empty() && e->tail <= 0) break; e->trash.clear(); }
        if (!n) { if (++idle > 20000) break; Sleep(1); continue; }
        idle = 0; std::memcpy(out + got * 2, buf.data(), size_t(n) * 8); got += n;
    }
    return got;
}
