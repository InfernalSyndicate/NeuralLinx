// NeuralLinx NR helper - runs NVIDIA's DLSS neural renderer (NGX feature 18)
// for the Linux host. Built with MinGW, run under Proton/Wine:
//   D3D12 -> vkd3d-proton -> the host's NVIDIA Vulkan driver
//   NGX   -> the driver's own Wine NGX DLL (Proton installs it with PROTON_ENABLE_NVAPI=1)
//
// Modes
//   nlx_nr.exe --shm Z:\dev\shm\neurallinx-...   serve frames for the Linux host (see nlx_wire.h)
//   nlx_nr.exe --selftest [--in a.ppm] [--out b.ppm] [--size 1280x720] [--frames 30]
//              run NR on a test image, report timings and how much the picture changed
//   nlx_nr.exe --probe                            create the device, init NGX, create the feature, exit
// Common
//   --dll-dir <windows path>   folder holding nvngx_dlssnr.dll (repeatable; searched in order)
//   --appdata <windows path>   NGX's writable data/log folder
//   --ngx-dll <name>           NGX DLL to load (default: try _nvngx.dll, then nvngx.dll)
//   --init-api auto|projectid|ext     --init-order version-first|info-first
//   --ngx-log 0|1|2            NGX logging level forwarded to stderr (default 1)
//   --log <path>               also append the log (and the self-test verdict) to this file
//
// Logs go to stderr. stdout carries only the binary protocol in --shm mode.

#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <d3d12.h>
#include <dxgi1_4.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <stdarg.h>
#include <ctype.h>
#include <io.h>
#include <functional>
#include <string>
#include <vector>

#include "nlx_wire.h"
#include "ngx_min.h"

#define NLX_HELPER_VERSION "0.2.0"

// ----------------------------------------------------------------------------- logging
// Everything goes to stderr AND, with --log, to a file: some launchers (Proton's
// "run" verb, which goes through steam.exe) do not pass a program's stdio through.
static FILE* g_logfile = nullptr;

static void log_line(const char* prefix, const char* text, int len) {
    fprintf(stderr, "%s %.*s\n", prefix, len, text);
    fflush(stderr);
    if (g_logfile) { fprintf(g_logfile, "%s %.*s\n", prefix, len, text); fflush(g_logfile); }
}

static void nlog(const char* fmt, ...) {
    char buf[2048];
    va_list ap;
    va_start(ap, fmt);
    vsnprintf(buf, sizeof buf, fmt, ap);
    va_end(ap);
    log_line("[nlx-nr]", buf, (int)strlen(buf));
}

static void ngx_log_cb(const char* msg, NVSDK_NGX_Logging_Level, int) {
    if (!msg) return;
    size_t n = strlen(msg);
    while (n && (msg[n - 1] == '\n' || msg[n - 1] == '\r')) n--;
    log_line("[ngx]", msg, (int)n);
}

static double now_ms() {
    static LARGE_INTEGER f = {};
    if (!f.QuadPart) QueryPerformanceFrequency(&f);
    LARGE_INTEGER c;
    QueryPerformanceCounter(&c);
    return (double)c.QuadPart * 1000.0 / (double)f.QuadPart;
}

static std::wstring widen(const char* s) {
    int n = MultiByteToWideChar(CP_UTF8, 0, s, -1, nullptr, 0);
    std::wstring w(n > 0 ? n - 1 : 0, L'\0');
    if (n > 1) MultiByteToWideChar(CP_UTF8, 0, s, -1, &w[0], n);
    return w;
}

// ----------------------------------------------------------------------------- options
struct Options {
    std::string shm;
    bool selftest = false, probe = false, list_presets = false;
    std::vector<std::wstring> dll_dirs;
    std::wstring appdata = L".";
    std::string ngx_dll;
    std::string log_path;
    std::string init_api = "auto";
    bool info_first = false;
    int ngx_log = 1;
    std::string in_ppm, out_ppm;
    unsigned w = 1280, h = 720;
    int frames = 30;
    float intensity = 0.7f, tone = 0.25f, structure = 0.75f, skin = -1.0f, scaling = 1.0f;
    int style = 2, preset = 1, passes = 1;
};

static bool parse_args(int argc, char** argv, Options& o) {
    for (int i = 1; i < argc; i++) {
        std::string a = argv[i];
        auto next = [&](const char* what) -> const char* {
            if (i + 1 >= argc) { nlog("missing value for %s", what); exit(2); }
            return argv[++i];
        };
        if (a == "--shm") o.shm = next("--shm");
        else if (a == "--selftest") o.selftest = true;
        else if (a == "--probe") o.probe = true;
        else if (a == "--list-presets") o.list_presets = true;
        else if (a == "--dll-dir") o.dll_dirs.push_back(widen(next("--dll-dir")));
        else if (a == "--appdata") o.appdata = widen(next("--appdata"));
        else if (a == "--ngx-dll") o.ngx_dll = next("--ngx-dll");
        else if (a == "--log") o.log_path = next("--log");
        else if (a == "--init-api") o.init_api = next("--init-api");
        else if (a == "--init-order") o.info_first = std::string(next("--init-order")) == "info-first";
        else if (a == "--ngx-log") o.ngx_log = atoi(next("--ngx-log"));
        else if (a == "--in") o.in_ppm = next("--in");
        else if (a == "--out") o.out_ppm = next("--out");
        else if (a == "--frames") o.frames = atoi(next("--frames"));
        else if (a == "--size") { if (sscanf(next("--size"), "%ux%u", &o.w, &o.h) != 2) return false; }
        else if (a == "--intensity") o.intensity = (float)atof(next("--intensity"));
        else if (a == "--scaling") o.scaling = (float)atof(next("--scaling"));
        else if (a == "--preset") o.preset = atoi(next("--preset"));
        else if (a == "--style") o.style = atoi(next("--style"));
        else if (a == "--passes") o.passes = atoi(next("--passes"));
        else if (a == "--version") { printf("nlx_nr %s\n", NLX_HELPER_VERSION); exit(0); }
        else { nlog("unknown argument: %s", a.c_str()); return false; }
    }
    return o.selftest || o.probe || o.list_presets || !o.shm.empty();
}

// ----------------------------------------------------------------------------- D3D12
struct Gpu {
    IDXGIFactory4* factory = nullptr;
    IDXGIAdapter1* adapter = nullptr;
    ID3D12Device* dev = nullptr;
    ID3D12CommandQueue* queue = nullptr;
    ID3D12CommandAllocator* alloc = nullptr;
    ID3D12GraphicsCommandList* list = nullptr;
    ID3D12Fence* fence = nullptr;
    HANDLE event = nullptr;
    UINT64 fence_value = 0;

    bool init() {
        HRESULT hr = CreateDXGIFactory1(__uuidof(IDXGIFactory4), (void**)&factory);
        if (FAILED(hr)) { nlog("CreateDXGIFactory1 failed 0x%08lx", (unsigned long)hr); return false; }
        for (UINT i = 0;; i++) {
            IDXGIAdapter1* a = nullptr;
            if (factory->EnumAdapters1(i, &a) == DXGI_ERROR_NOT_FOUND) break;
            DXGI_ADAPTER_DESC1 d;
            a->GetDesc1(&d);
            char name[256];
            WideCharToMultiByte(CP_UTF8, 0, d.Description, -1, name, sizeof name, nullptr, nullptr);
            nlog("adapter %u: %s vendor 0x%04x device 0x%04x vram %llu MB", i, name, d.VendorId, d.DeviceId,
                 (unsigned long long)(d.DedicatedVideoMemory >> 20));
            if (!adapter && d.VendorId == 0x10DE && !(d.Flags & DXGI_ADAPTER_FLAG_SOFTWARE)) adapter = a;
            else a->Release();
        }
        if (!adapter) {
            nlog("no NVIDIA adapter: DXGI must report vendor 0x10DE (Proton: PROTON_ENABLE_NVAPI=1)");
            return false;
        }
        hr = D3D12CreateDevice(adapter, D3D_FEATURE_LEVEL_12_0, __uuidof(ID3D12Device), (void**)&dev);
        if (FAILED(hr)) { nlog("D3D12CreateDevice failed 0x%08lx", (unsigned long)hr); return false; }
        D3D12_COMMAND_QUEUE_DESC qd = {};
        qd.Type = D3D12_COMMAND_LIST_TYPE_DIRECT;
        // High priority, so the neural pass is not starved by the game sharing the GPU.
        qd.Priority = D3D12_COMMAND_QUEUE_PRIORITY_HIGH;
        if (FAILED(dev->CreateCommandQueue(&qd, __uuidof(ID3D12CommandQueue), (void**)&queue))) {
            nlog("high-priority queue refused - using a normal one");
            qd.Priority = D3D12_COMMAND_QUEUE_PRIORITY_NORMAL;
            if (FAILED(dev->CreateCommandQueue(&qd, __uuidof(ID3D12CommandQueue), (void**)&queue))) return false;
        } else {
            nlog("GPU queue: high priority");
        }
        if (FAILED(dev->CreateCommandAllocator(D3D12_COMMAND_LIST_TYPE_DIRECT, __uuidof(ID3D12CommandAllocator),
                                               (void**)&alloc))) return false;
        if (FAILED(dev->CreateCommandList(0, D3D12_COMMAND_LIST_TYPE_DIRECT, alloc, nullptr,
                                          __uuidof(ID3D12GraphicsCommandList), (void**)&list))) return false;
        list->Close();
        if (FAILED(dev->CreateFence(0, D3D12_FENCE_FLAG_NONE, __uuidof(ID3D12Fence), (void**)&fence))) return false;
        event = CreateEventW(nullptr, FALSE, FALSE, nullptr);
        nlog("D3D12 device ready");
        return true;
    }
    void begin() {
        alloc->Reset();
        list->Reset(alloc, nullptr);
    }
    // Wait until the GPU has finished everything submitted so far (no command list involved).
    bool idle() {
        fence_value++;
        queue->Signal(fence, fence_value);
        if (fence->GetCompletedValue() < fence_value) {
            fence->SetEventOnCompletion(fence_value, event);
            if (WaitForSingleObject(event, 10000) != WAIT_OBJECT_0) { nlog("GPU idle wait timed out"); return false; }
        }
        return true;
    }
    bool submit_and_wait() {
        if (FAILED(list->Close())) { nlog("command list Close failed"); return false; }
        ID3D12CommandList* lists[] = {list};
        queue->ExecuteCommandLists(1, lists);
        fence_value++;
        queue->Signal(fence, fence_value);
        if (fence->GetCompletedValue() < fence_value) {
            fence->SetEventOnCompletion(fence_value, event);
            if (WaitForSingleObject(event, 10000) != WAIT_OBJECT_0) { nlog("GPU wait timed out"); return false; }
        }
        return true;
    }
    void barrier(ID3D12Resource* r, D3D12_RESOURCE_STATES from, D3D12_RESOURCE_STATES to) {
        if (from == to) return;
        D3D12_RESOURCE_BARRIER b = {};
        b.Type = D3D12_RESOURCE_BARRIER_TYPE_TRANSITION;
        b.Transition.pResource = r;
        b.Transition.Subresource = D3D12_RESOURCE_BARRIER_ALL_SUBRESOURCES;
        b.Transition.StateBefore = from;
        b.Transition.StateAfter = to;
        list->ResourceBarrier(1, &b);
    }
    ID3D12Resource* tex2d(unsigned w, unsigned h, DXGI_FORMAT fmt, D3D12_RESOURCE_FLAGS flags,
                          D3D12_RESOURCE_STATES state) {
        D3D12_HEAP_PROPERTIES hp = {};
        hp.Type = D3D12_HEAP_TYPE_DEFAULT;
        D3D12_RESOURCE_DESC d = {};
        d.Dimension = D3D12_RESOURCE_DIMENSION_TEXTURE2D;
        d.Width = w; d.Height = h; d.DepthOrArraySize = 1; d.MipLevels = 1;
        d.Format = fmt; d.SampleDesc.Count = 1;
        d.Layout = D3D12_TEXTURE_LAYOUT_UNKNOWN;
        d.Flags = flags;
        ID3D12Resource* r = nullptr;
        HRESULT hr = dev->CreateCommittedResource(&hp, D3D12_HEAP_FLAG_NONE, &d, state, nullptr,
                                                  __uuidof(ID3D12Resource), (void**)&r);
        if (FAILED(hr)) nlog("CreateCommittedResource(tex %ux%u fmt %d) failed 0x%08lx", w, h, (int)fmt,
                             (unsigned long)hr);
        return r;
    }
    ID3D12Resource* buffer(UINT64 size, D3D12_HEAP_TYPE type, D3D12_RESOURCE_STATES state) {
        D3D12_HEAP_PROPERTIES hp = {};
        hp.Type = type;
        D3D12_RESOURCE_DESC d = {};
        d.Dimension = D3D12_RESOURCE_DIMENSION_BUFFER;
        d.Width = size; d.Height = 1; d.DepthOrArraySize = 1; d.MipLevels = 1;
        d.Format = DXGI_FORMAT_UNKNOWN; d.SampleDesc.Count = 1;
        d.Layout = D3D12_TEXTURE_LAYOUT_ROW_MAJOR;
        ID3D12Resource* r = nullptr;
        HRESULT hr = dev->CreateCommittedResource(&hp, D3D12_HEAP_FLAG_NONE, &d, state, nullptr,
                                                  __uuidof(ID3D12Resource), (void**)&r);
        if (FAILED(hr)) nlog("CreateCommittedResource(buffer %llu) failed 0x%08lx", (unsigned long long)size,
                             (unsigned long)hr);
        return r;
    }
    void footprint(unsigned w, unsigned h, DXGI_FORMAT fmt, D3D12_PLACED_SUBRESOURCE_FOOTPRINT* fp, UINT64* total) {
        D3D12_RESOURCE_DESC d = {};
        d.Dimension = D3D12_RESOURCE_DIMENSION_TEXTURE2D;
        d.Width = w; d.Height = h; d.DepthOrArraySize = 1; d.MipLevels = 1;
        d.Format = fmt; d.SampleDesc.Count = 1;
        UINT rows; UINT64 row_size;
        dev->GetCopyableFootprints(&d, 0, 1, 0, fp, &rows, &row_size, total);
    }
};

template <class T> static void release(T*& p) { if (p) { p->Release(); p = nullptr; } }

// ----------------------------------------------------------------------------- NGX
struct Ngx {
    HMODULE dll = nullptr;
    PFN_Shutdown1 shutdown1 = nullptr;
    PFN_AllocParams alloc_params = nullptr;
    PFN_DestroyParams destroy_params = nullptr;
    PFN_CreateFeature create_feature = nullptr;
    PFN_ReleaseFeature release_feature = nullptr;
    PFN_EvaluateFeature evaluate = nullptr;
    NgxParams params;
    std::vector<NVSDK_NGX_Handle*> features;   // one per chained pass
    bool ready = false;
    std::vector<const wchar_t*> path_ptrs;
    NVSDK_NGX_FeatureCommonInfo info = {};

    FARPROC sym(const char* n) { return dll ? GetProcAddress(dll, n) : nullptr; }

    NVSDK_NGX_Result init(Gpu& g, const Options& o) {
        std::vector<std::string> names;
        if (!o.ngx_dll.empty()) names.push_back(o.ngx_dll);
        else { names.push_back("_nvngx.dll"); names.push_back("nvngx.dll"); }
        for (auto& n : names) {
            dll = LoadLibraryA(n.c_str());
            if (dll && GetProcAddress(dll, "NVSDK_NGX_D3D12_CreateFeature")) { nlog("NGX core: %s", n.c_str()); break; }
            if (dll) { nlog("%s loaded but has no NVSDK_NGX_D3D12_CreateFeature export", n.c_str()); FreeLibrary(dll); }
            else nlog("%s: LoadLibrary failed (error %lu)", n.c_str(), GetLastError());
            dll = nullptr;
        }
        if (!dll) {
            nlog("no NGX core DLL. Proton copies the driver's nvngx.dll into the prefix only with "
                 "PROTON_ENABLE_NVAPI=1, and the driver must ship /usr/lib/nvidia/wine/nvngx.dll");
            return 0xBAD00002u;
        }
        shutdown1 = (PFN_Shutdown1)sym("NVSDK_NGX_D3D12_Shutdown1");
        alloc_params = (PFN_AllocParams)sym("NVSDK_NGX_D3D12_AllocateParameters");
        destroy_params = (PFN_DestroyParams)sym("NVSDK_NGX_D3D12_DestroyParameters");
        create_feature = (PFN_CreateFeature)sym("NVSDK_NGX_D3D12_CreateFeature");
        release_feature = (PFN_ReleaseFeature)sym("NVSDK_NGX_D3D12_ReleaseFeature");
        evaluate = (PFN_EvaluateFeature)sym("NVSDK_NGX_D3D12_EvaluateFeature");
        if (!alloc_params || !create_feature || !evaluate || !release_feature) {
            nlog("NGX core is missing exports: alloc=%p create=%p eval=%p release=%p",
                 (void*)alloc_params, (void*)create_feature, (void*)evaluate, (void*)release_feature);
            return 0xBAD00012u;
        }

        for (auto& p : o.dll_dirs) path_ptrs.push_back(p.c_str());
        info.PathListInfo.Path = path_ptrs.empty() ? nullptr : path_ptrs.data();
        info.PathListInfo.Length = (unsigned)path_ptrs.size();
        info.LoggingInfo.LoggingCallback = o.ngx_log ? ngx_log_cb : nullptr;
        info.LoggingInfo.MinimumLoggingLevel = (NVSDK_NGX_Logging_Level)o.ngx_log;
        // NGX's other sinks include the process's stdout - our protocol channel in server mode.
        info.LoggingInfo.DisableOtherLoggingSinks = true;
        for (auto& p : o.dll_dirs) {
            char s[1024];
            WideCharToMultiByte(CP_UTF8, 0, p.c_str(), -1, s, sizeof s, nullptr, nullptr);
            nlog("feature search path: %s", s);
        }

        // A fixed, made-up project id: NGX wants one per application.
        const char* project = "5e1c4b0e-6b2a-4c55-9a3e-0e6c1e9a4b71";
        NVSDK_NGX_Result r = 0xBAD00012u;
        bool tried = false;
        if (o.init_api == "auto" || o.init_api == "projectid") {
            FARPROC f = sym("NVSDK_NGX_D3D12_Init_ProjectID");
            if (!f) f = sym("NVSDK_NGX_D3D12_Init_with_ProjectID");
            if (f) {
                tried = true;
                r = o.info_first
                    ? ((PFN_Init_ProjectID_InfoFirst)f)(project, NVSDK_NGX_ENGINE_TYPE_CUSTOM, "1.0", o.appdata.c_str(),
                                                        g.dev, &info, NVSDK_NGX_Version_API)
                    : ((PFN_Init_ProjectID)f)(project, NVSDK_NGX_ENGINE_TYPE_CUSTOM, "1.0", o.appdata.c_str(),
                                              g.dev, NVSDK_NGX_Version_API, &info);
                nlog("NGX Init (project id) -> 0x%08x", r);
            }
        }
        if (!NGX_OK(r) && (o.init_api == "auto" || o.init_api == "ext")) {
            FARPROC f = sym("NVSDK_NGX_D3D12_Init_Ext");
            if (f) {
                tried = true;
                r = o.info_first
                    ? ((PFN_Init_Ext_InfoFirst)f)(0x4E4C58ull, o.appdata.c_str(), g.dev, &info, NVSDK_NGX_Version_API)
                    : ((PFN_Init_Ext)f)(0x4E4C58ull, o.appdata.c_str(), g.dev, NVSDK_NGX_Version_API, &info);
                nlog("NGX Init_Ext -> 0x%08x", r);
            }
        }
        if (!tried) { nlog("NGX core exports no D3D12 Init entry point"); return 0xBAD00012u; }
        if (!NGX_OK(r)) return r;

        r = alloc_params(&params.p);
        if (!NGX_OK(r) || !params.p) { nlog("AllocateParameters -> 0x%08x", r); return r; }
        ready = true;
        return r;
    }

    NVSDK_NGX_Result create(Gpu& g, unsigned w, unsigned h, int preset, float scaling, unsigned count) {
        release_current(g);
        for (unsigned i = 0; i < count; i++) {
            NVSDK_NGX_Handle* hnd = nullptr;
            NVSDK_NGX_Result r = create_one(g, w, h, preset, scaling, &hnd);
            if (!NGX_OK(r)) { release_current(g); return r; }
            features.push_back(hnd);
        }
        nlog("%u NR pass(es) ready, each with its own feature and temporal history", count);
        return NVSDK_NGX_Result_Success;
    }

    NVSDK_NGX_Result create_one(Gpu& g, unsigned w, unsigned h, int preset, float scaling, NVSDK_NGX_Handle** out) {
        params.reset();
        params.setUI("Width", w);
        params.setUI("Height", h);
        params.setUI("OutWidth", w);
        params.setUI("OutHeight", h);
        params.setUI("CreationNodeMask", 1);
        params.setUI("VisibilityNodeMask", 1);
        params.setUI("DLSSNR.Width", w);
        params.setUI("DLSSNR.Height", h);
        params.setF("DLSSNR.ScalingRatio", scaling);
        params.setI("DLSSNR.Hint.Render.Preset", preset);
        params.setI("DLSSNR.Enabled", 1);
        g.begin();
        double t = now_ms();
        NVSDK_NGX_Result r = create_feature(g.list, NGX_FEATURE_NEURAL_RENDERING, params.p, out);
        bool ok = g.submit_and_wait();
        nlog("CreateFeature(18) %ux%u preset %d scaling %.2f -> 0x%08x in %.0f ms", w, h, preset, scaling, r,
             now_ms() - t);
        if (!ok) return 0xBAD00002u;
        if (!NGX_OK(r)) *out = nullptr;
        return r;
    }

    void release_current(Gpu& g) {
        if (features.empty()) return;
        g.idle();   // nothing in flight may still reference them
        for (auto* f : features) if (f) release_feature(f);
        features.clear();
    }

    void shutdown(Gpu& g) {
        nlog("shutdown: releasing the feature");
        release_current(g);
        nlog("shutdown: destroying parameters");
        if (params.p && destroy_params) destroy_params(params.p);
        params.p = nullptr;
        // NGX Shutdown1 has been seen not to return under Wine; the process is terminated right
        // after this (finish()), which releases everything NGX holds, so it is skipped.
        nlog("shutdown: done (NGX Shutdown1 skipped, the process exits now)");
        ready = false;
    }
};

// ----------------------------------------------------------------------------- the NR pass
// Settings of one NR pass.
struct PassParams {
    float intensity = 0.7f, tone = 0.25f, structure = 0.75f, skin = -1.0f;
    int style = 2, automask = 1;
};

struct Frame {
    PassParams pass[NLX_MAX_PASSES];   // per-pass settings (pass 0 also from the FRAME message)
    const uint8_t* in = nullptr;   // w*h*4, tightly packed
    const uint8_t* mvec = nullptr; // w*h*4 RG16F or null
    uint8_t* out = nullptr;        // w*h*4 RGBA8
    unsigned w = 0, h = 0, fmt = NLX_FMT_BGRA8, flags = 0;
    float intensity = 0.7f, tone = 0.25f, structure = 0.75f, skin = -1.0f, mvec_scale = 1.0f;
    float wipe = 0.5f;                 // before/after wipe position (fraction of the width)
    int style = 2;
};

// ----------------------------------------------------------------------------- CPU helpers (Boost)
// A minimal parallel-for on Win32 threads (no dependency on the toolchain's std::thread model).
struct RowJob { std::function<void(unsigned, unsigned)>* fn; unsigned a, b; };
static DWORD WINAPI row_job_main(LPVOID p) {
    RowJob* j = (RowJob*)p;
    (*j->fn)(j->a, j->b);
    return 0;
}
static void parallel_rows(unsigned n, std::function<void(unsigned, unsigned)> fn) {
    SYSTEM_INFO si;
    GetSystemInfo(&si);
    unsigned t = si.dwNumberOfProcessors ? si.dwNumberOfProcessors : 1;
    if (t > 8) t = 8;
    if (n < 64) t = 1;
    if (t == 1) { fn(0, n); return; }
    unsigned chunk = (n + t - 1) / t;
    std::vector<RowJob> jobs;
    std::vector<HANDLE> hs;
    jobs.reserve(t);
    for (unsigned i = 0; i < t; i++) {
        unsigned a = i * chunk, b = a + chunk < n ? a + chunk : n;
        if (a >= b) break;
        jobs.push_back({&fn, a, b});
    }
    for (size_t i = 1; i < jobs.size(); i++) {
        HANDLE h = CreateThread(nullptr, 0, row_job_main, &jobs[i], 0, nullptr);
        if (h) hs.push_back(h); else fn(jobs[i].a, jobs[i].b);
    }
    fn(jobs[0].a, jobs[0].b);   // this thread takes the first chunk
    if (!hs.empty()) WaitForMultipleObjects((DWORD)hs.size(), hs.data(), TRUE, INFINITE);
    for (HANDLE h : hs) CloseHandle(h);
}

// Bilinear taps from a destination axis of `dn` samples onto a source axis of `sn` samples.
static void taps(unsigned dn, unsigned sn, std::vector<int>& i0, std::vector<int>& i1, std::vector<int>& wt) {
    i0.resize(dn); i1.resize(dn); wt.resize(dn);
    for (unsigned d = 0; d < dn; d++) {
        float s = ((float)d + 0.5f) * (float)sn / (float)dn - 0.5f;
        if (s < 0) s = 0;
        int a = (int)s;
        if (a > (int)sn - 1) a = (int)sn - 1;
        int b = a + 1 < (int)sn ? a + 1 : (int)sn - 1;
        i0[d] = a; i1[d] = b; wt[d] = (int)((s - (float)a) * 256.0f + 0.5f);
    }
}

// The host's frame (any of our formats) shrunk to ws x hs, as RGBA8 (alpha 255).
static void shrink_to_rgba(const Frame& f, unsigned ws, unsigned hs, uint8_t* dst) {
    bool bgr = (f.fmt == NLX_FMT_BGRA8 || f.fmt == NLX_FMT_BGRX8);
    std::vector<int> x0, x1, wx, y0, y1, wy;
    taps(ws, f.w, x0, x1, wx);
    taps(hs, f.h, y0, y1, wy);
    parallel_rows(hs, [&](unsigned ya, unsigned yb) {
        for (unsigned y = ya; y < yb; y++) {
            const uint8_t* ra = f.in + (size_t)y0[y] * f.w * 4;
            const uint8_t* rb = f.in + (size_t)y1[y] * f.w * 4;
            uint8_t* o = dst + (size_t)y * ws * 4;
            int fy = wy[y];
            for (unsigned x = 0; x < ws; x++) {
                int a = x0[x] * 4, b = x1[x] * 4, fx = wx[x];
                for (int c = 0; c < 3; c++) {
                    int top = ra[a + c] * 256 + (ra[b + c] - ra[a + c]) * fx;
                    int bot = rb[a + c] * 256 + (rb[b + c] - rb[a + c]) * fx;
                    int v = (top * 256 + (bot - top) * fy + 32768) >> 16;
                    o[x * 4 + (bgr ? 2 - c : c)] = (uint8_t)(v < 0 ? 0 : v > 255 ? 255 : v);
                }
                o[x * 4 + 3] = 255;
            }
        }
    });
}

// Motion field (RG16F, full size) to ws x hs, nearest sample; values stay in full-size pixels
// (the evaluate call scales them with MVecScale).
static void shrink_mvec(const Frame& f, unsigned ws, unsigned hs, uint8_t* dst) {
    for (unsigned y = 0; y < hs; y++) {
        unsigned sy = (unsigned)(((uint64_t)y * f.h + f.h / 2) / hs);
        if (sy >= f.h) sy = f.h - 1;
        const uint32_t* src = (const uint32_t*)(f.mvec + (size_t)sy * f.w * 4);
        uint32_t* o = (uint32_t*)(dst + (size_t)y * ws * 4);
        for (unsigned x = 0; x < ws; x++) {
            unsigned sx = (unsigned)(((uint64_t)x * f.w + f.w / 2) / ws);
            o[x] = src[sx < f.w ? sx : f.w - 1];
        }
    }
}

// Boost composite: OUT = original + upscaled(NR output - NR input), both at ws x hs.
// Only NR's change is upscaled, so detail the network never saw stays at full resolution.
// Separable: the change is upscaled horizontally once per small row (int16, 1/16 steps), then
// each output pixel is one vertical blend of two such rows.
static void add_upscaled_change(const Frame& f, const uint8_t* s_in, const uint8_t* s_out, unsigned ws, unsigned hs) {
    bool bgr = (f.fmt == NLX_FMT_BGRA8 || f.fmt == NLX_FMT_BGRX8);
    std::vector<int> x0, x1, wx, y0, y1, wy;
    taps(f.w, ws, x0, x1, wx);
    taps(f.h, hs, y0, y1, wy);
    static std::vector<int16_t> rows;                 // hs rows x f.w x 3, the change in 1/16 steps
    rows.resize((size_t)hs * f.w * 3);
    parallel_rows(hs, [&](unsigned ya, unsigned yb) {
        for (unsigned y = ya; y < yb; y++) {
            const uint8_t* i = s_in + (size_t)y * ws * 4;
            const uint8_t* o = s_out + (size_t)y * ws * 4;
            int16_t* r = rows.data() + (size_t)y * f.w * 3;
            for (unsigned x = 0; x < f.w; x++) {
                int a = x0[x] * 4, b = x1[x] * 4, fx = wx[x];
                for (int c = 0; c < 3; c++) {
                    int ra = o[a + c] - i[a + c], rb = o[b + c] - i[b + c];
                    r[x * 3 + c] = (int16_t)((ra * 256 + (rb - ra) * fx) >> 4);   // x16
                }
            }
        }
    });
    parallel_rows(f.h, [&](unsigned ya, unsigned yb) {
        for (unsigned y = ya; y < yb; y++) {
            const int16_t* ra = rows.data() + (size_t)y0[y] * f.w * 3;
            const int16_t* rb = rows.data() + (size_t)y1[y] * f.w * 3;
            const uint8_t* src = f.in + (size_t)y * f.w * 4;
            uint8_t* dst = f.out + (size_t)y * f.w * 4;
            int fy = wy[y];
            for (unsigned x = 0; x < f.w; x++) {
                for (int c = 0; c < 3; c++) {
                    int top = ra[x * 3 + c], bot = rb[x * 3 + c];
                    int r = top * 256 + (bot - top) * fy;                  // x16 x256
                    int v = src[x * 4 + (bgr ? 2 - c : c)] + ((r + 2048) >> 12);   // round to nearest
                    dst[x * 4 + c] = (uint8_t)(v < 0 ? 0 : v > 255 ? 255 : v);
                }
                dst[x * 4 + 3] = 255;
            }
        }
    });
}

struct Timings { double upload = 0, gpu = 0, readback = 0, total = 0, change = 0; };

// Mean absolute difference between the host's frame and NR's output (0..255), on every 8th
// pixel in both directions: a cheap, objective "did NR change the picture" number.
static double picture_change(const Frame& f) {
    bool host_bgr = (f.fmt == NLX_FMT_BGRA8 || f.fmt == NLX_FMT_BGRX8);
    double sum = 0;
    size_t n = 0;
    for (unsigned y = 0; y < f.h; y += 8)
        for (unsigned x = 0; x < f.w; x += 8) {
            const uint8_t* a = f.in + ((size_t)y * f.w + x) * 4;
            const uint8_t* b = f.out + ((size_t)y * f.w + x) * 4;
            int r = host_bgr ? a[2] : a[0], g = a[1], bl = host_bgr ? a[0] : a[2];
            sum += abs(r - b[0]) + abs(g - b[1]) + abs(bl - b[2]);
            n += 3;
        }
    return n ? sum / n : 0;
}

// Before/after wipe: left of the wipe the untouched input (as RGBA), right of it NR.
static void split_view(const Frame& f) {
    bool host_bgr = (f.fmt == NLX_FMT_BGRA8 || f.fmt == NLX_FMT_BGRX8);
    float pos = f.wipe > 0.0f && f.wipe < 1.0f ? f.wipe : 0.5f;
    unsigned cut = (unsigned)(f.w * pos);
    if (cut >= f.w) cut = f.w - 1;
    for (unsigned y = 0; y < f.h; y++) {
        const uint32_t* src = (const uint32_t*)(f.in + (size_t)y * f.w * 4);
        uint32_t* dst = (uint32_t*)(f.out + (size_t)y * f.w * 4);
        for (unsigned x = 0; x < cut; x++) {
            uint32_t p = src[x];
            if (host_bgr) p = (p & 0xFF00FF00u) | ((p & 0xFFu) << 16) | ((p >> 16) & 0xFFu);
            dst[x] = p | 0xFF000000u;
        }
        dst[cut] = 0xFFFFFFFFu;   // a thin white divider
    }
}

struct Pass {
    unsigned w = 0, h = 0;
    bool bgra_texture = true;     // false after the runtime refused a BGRA input: swizzle on the CPU
    bool cpu_swizzle = false;
    ID3D12Resource *color = nullptr, *mvec = nullptr, *upload = nullptr, *readback = nullptr;
    std::vector<ID3D12Resource*> outs;               // one output per chained pass
    std::vector<D3D12_RESOURCE_STATES> st_outs;
    D3D12_PLACED_SUBRESOURCE_FOOTPRINT fp_color = {}, fp_mvec = {}, fp_out = {};
    UINT64 mvec_offset = 0;
    D3D12_RESOURCE_STATES st_color = D3D12_RESOURCE_STATE_COPY_DEST, st_mvec = D3D12_RESOURCE_STATE_COPY_DEST;
    uint8_t* upload_ptr = nullptr;
    uint8_t* readback_ptr = nullptr;

    void free_all() {
        if (upload && upload_ptr) upload->Unmap(0, nullptr);
        if (readback && readback_ptr) readback->Unmap(0, nullptr);
        upload_ptr = readback_ptr = nullptr;
        release(color); release(mvec); release(upload); release(readback);
        for (auto*& o : outs) release(o);
        outs.clear(); st_outs.clear();
        w = h = 0;
    }

    bool ensure(Gpu& g, unsigned nw, unsigned nh, bool want_bgra, unsigned passes) {
        if (nw == w && nh == h && want_bgra == bgra_texture && color && outs.size() == passes) return true;
        g.idle();
        free_all();
        bgra_texture = want_bgra;
        DXGI_FORMAT cf = bgra_texture ? DXGI_FORMAT_B8G8R8A8_UNORM : DXGI_FORMAT_R8G8B8A8_UNORM;
        color = g.tex2d(nw, nh, cf, D3D12_RESOURCE_FLAG_NONE, D3D12_RESOURCE_STATE_COPY_DEST);
        mvec = g.tex2d(nw, nh, DXGI_FORMAT_R16G16_FLOAT, D3D12_RESOURCE_FLAG_NONE, D3D12_RESOURCE_STATE_COPY_DEST);
        bool outs_ok = true;
        for (unsigned i = 0; i < passes; i++) {
            ID3D12Resource* o = g.tex2d(nw, nh, DXGI_FORMAT_R8G8B8A8_UNORM, D3D12_RESOURCE_FLAG_ALLOW_UNORDERED_ACCESS,
                                        D3D12_RESOURCE_STATE_UNORDERED_ACCESS);
            outs.push_back(o);
            st_outs.push_back(D3D12_RESOURCE_STATE_UNORDERED_ACCESS);
            outs_ok = outs_ok && o;
        }
        st_color = st_mvec = D3D12_RESOURCE_STATE_COPY_DEST;
        UINT64 t_color = 0, t_mvec = 0, t_out = 0;
        g.footprint(nw, nh, cf, &fp_color, &t_color);
        g.footprint(nw, nh, DXGI_FORMAT_R16G16_FLOAT, &fp_mvec, &t_mvec);
        g.footprint(nw, nh, DXGI_FORMAT_R8G8B8A8_UNORM, &fp_out, &t_out);
        mvec_offset = (t_color + 511) & ~511ull;
        fp_mvec.Offset = mvec_offset;
        upload = g.buffer(mvec_offset + t_mvec, D3D12_HEAP_TYPE_UPLOAD, D3D12_RESOURCE_STATE_GENERIC_READ);
        readback = g.buffer(t_out, D3D12_HEAP_TYPE_READBACK, D3D12_RESOURCE_STATE_COPY_DEST);
        if (!color || !mvec || !outs_ok || !upload || !readback) { free_all(); return false; }
        D3D12_RANGE none = {0, 0};
        if (FAILED(upload->Map(0, &none, (void**)&upload_ptr)) ||
            FAILED(readback->Map(0, nullptr, (void**)&readback_ptr))) {
            nlog("Map failed"); free_all(); return false;
        }
        w = nw; h = nh;
        nlog("textures %ux%u ready for %u pass(es) (color %s%s)", w, h, passes, bgra_texture ? "BGRA8" : "RGBA8",
             cpu_swizzle ? ", swizzled on the CPU" : "");
        return true;
    }

    // Copy the host's rows into the upload buffer: fix alpha for X formats and
    // swizzle when the texture format does not match the host's byte order.
    void stage_color(const Frame& f) {
        bool host_bgr = (f.fmt == NLX_FMT_BGRA8 || f.fmt == NLX_FMT_BGRX8);
        bool force_alpha = (f.fmt == NLX_FMT_BGRX8 || f.fmt == NLX_FMT_RGBX8);
        bool swap = host_bgr != bgra_texture;
        for (unsigned y = 0; y < h; y++) {
            const uint32_t* src = (const uint32_t*)(f.in + (size_t)y * w * 4);
            uint32_t* dst = (uint32_t*)(upload_ptr + fp_color.Offset + (size_t)y * fp_color.Footprint.RowPitch);
            if (!swap && !force_alpha) { memcpy(dst, src, (size_t)w * 4); continue; }
            for (unsigned x = 0; x < w; x++) {
                uint32_t p = src[x];
                if (swap) p = (p & 0xFF00FF00u) | ((p & 0xFFu) << 16) | ((p >> 16) & 0xFFu);
                if (force_alpha) p |= 0xFF000000u;
                dst[x] = p;
            }
        }
    }

    NVSDK_NGX_Result run(Gpu& g, Ngx& n, const Frame& f, Timings& t) {
        double t0 = now_ms();
        stage_color(f);
        bool use_mvec = (f.flags & NLX_FLAG_MVEC) && f.mvec;
        if (use_mvec)
            for (unsigned y = 0; y < h; y++)
                memcpy(upload_ptr + fp_mvec.Offset + (size_t)y * fp_mvec.Footprint.RowPitch, f.mvec + (size_t)y * w * 4,
                       (size_t)w * 4);
        double t1 = now_ms();

        g.begin();
        g.barrier(color, st_color, D3D12_RESOURCE_STATE_COPY_DEST);
        D3D12_TEXTURE_COPY_LOCATION dst = {}, src = {};
        dst.pResource = color; dst.Type = D3D12_TEXTURE_COPY_TYPE_SUBRESOURCE_INDEX; dst.SubresourceIndex = 0;
        src.pResource = upload; src.Type = D3D12_TEXTURE_COPY_TYPE_PLACED_FOOTPRINT; src.PlacedFootprint = fp_color;
        g.list->CopyTextureRegion(&dst, 0, 0, 0, &src, nullptr);
        const D3D12_RESOURCE_STATES srv = (D3D12_RESOURCE_STATES)(D3D12_RESOURCE_STATE_NON_PIXEL_SHADER_RESOURCE |
                                                                  D3D12_RESOURCE_STATE_PIXEL_SHADER_RESOURCE);
        g.barrier(color, D3D12_RESOURCE_STATE_COPY_DEST, srv);
        st_color = srv;
        if (use_mvec) {
            g.barrier(mvec, st_mvec, D3D12_RESOURCE_STATE_COPY_DEST);
            dst.pResource = mvec;
            src.PlacedFootprint = fp_mvec;
            g.list->CopyTextureRegion(&dst, 0, 0, 0, &src, nullptr);
            g.barrier(mvec, D3D12_RESOURCE_STATE_COPY_DEST, srv);
            st_mvec = srv;
        }
        for (size_t i = 0; i < outs.size(); i++) {
            g.barrier(outs[i], st_outs[i], D3D12_RESOURCE_STATE_UNORDERED_ACCESS);
            st_outs[i] = D3D12_RESOURCE_STATE_UNORDERED_ACCESS;
        }

        NVSDK_NGX_Result r = NVSDK_NGX_Result_Success;
        for (size_t i = 0; i < outs.size() && i < n.features.size(); i++) {
        ID3D12Resource* input = color;
        if (i > 0) {   // the previous pass's output becomes this pass's input
            g.barrier(outs[i - 1], D3D12_RESOURCE_STATE_UNORDERED_ACCESS, srv);
            st_outs[i - 1] = srv;
            input = outs[i - 1];
        }
        const NgxParams& p = n.params;
        p.setRes("DLSSNR.Color", input);
        p.setRes("DLSSNR.Output", outs[i]);
        p.setRes("DLSSNR.MVec", use_mvec ? mvec : nullptr);
        p.setF("DLSSNR.MVecScaleX", f.mvec_scale);
        p.setF("DLSSNR.MVecScaleY", f.mvec_scale);
        p.setUI("DLSSNR.Width", w);
        p.setUI("DLSSNR.Height", h);
        p.setUI("DLSSNR.ColorSubrectBaseX", 0);
        p.setUI("DLSSNR.ColorSubrectBaseY", 0);
        p.setUI("DLSSNR.ColorSubrectWidth", w);
        p.setUI("DLSSNR.ColorSubrectHeight", h);
        p.setUI("DLSSNR.OutputSubrectBaseX", 0);
        p.setUI("DLSSNR.OutputSubrectBaseY", 0);
        p.setUI("DLSSNR.OutputSubrectWidth", w);
        p.setUI("DLSSNR.OutputSubrectHeight", h);
        if (use_mvec) {
            p.setUI("DLSSNR.MVecSubrectBaseX", 0);
            p.setUI("DLSSNR.MVecSubrectBaseY", 0);
            p.setUI("DLSSNR.MVecSubrectWidth", w);
            p.setUI("DLSSNR.MVecSubrectHeight", h);
        }
        p.setI("DLSSNR.Enabled", 1);
        p.setI("DLSSNR.Reset", (f.flags & NLX_FLAG_RESET) ? 1 : 0);
        const PassParams& pp = f.pass[i < NLX_MAX_PASSES ? i : NLX_MAX_PASSES - 1];
        p.setI("DLSSNR.Style", pp.style);
        p.setI("DLSSNR.UseAutoMask", pp.automask);
        p.setF("DLSSNR.Intensity", pp.intensity);
        p.setF("DLSSNR.LocalToneStrength", pp.tone);
        p.setF("DLSSNR.LocalStructureStrength", pp.structure);
        p.setF("DLSSNR.SkinStructureStrength", pp.skin);
        NVSDK_NGX_Result ri = n.evaluate(g.list, n.features[i], p.p, nullptr);
        if (!NGX_OK(ri)) { r = ri; break; }
        }
        ID3D12Resource* output = outs.back();
        g.barrier(output, D3D12_RESOURCE_STATE_UNORDERED_ACCESS, D3D12_RESOURCE_STATE_COPY_SOURCE);
        D3D12_TEXTURE_COPY_LOCATION rdst = {}, rsrc = {};
        rdst.pResource = readback; rdst.Type = D3D12_TEXTURE_COPY_TYPE_PLACED_FOOTPRINT; rdst.PlacedFootprint = fp_out;
        rsrc.pResource = output; rsrc.Type = D3D12_TEXTURE_COPY_TYPE_SUBRESOURCE_INDEX; rsrc.SubresourceIndex = 0;
        g.list->CopyTextureRegion(&rdst, 0, 0, 0, &rsrc, nullptr);
        g.barrier(output, D3D12_RESOURCE_STATE_COPY_SOURCE, D3D12_RESOURCE_STATE_UNORDERED_ACCESS);
        bool ok = g.submit_and_wait();
        double t2 = now_ms();

        for (unsigned y = 0; y < h; y++)
            memcpy(f.out + (size_t)y * w * 4, readback_ptr + fp_out.Offset + (size_t)y * fp_out.Footprint.RowPitch,
                   (size_t)w * 4);
        double t3 = now_ms();
        t.upload = t1 - t0; t.gpu = t2 - t1; t.readback = t3 - t2; t.total = t3 - t0;
        t.change = picture_change(f);
        if (f.flags & NLX_FLAG_SPLIT) split_view(f);
        return ok ? r : 0xBAD00002u;
    }
};

// Is the NGX result one of the "this input format is not accepted" codes?
static bool format_refused(NVSDK_NGX_Result r) { return r == 0xBAD00008u || r == 0xBAD0000Eu; }

struct Engine {
    Gpu g;
    Ngx n;
    Pass pass;
    unsigned feat_w = 0, feat_h = 0;
    int feat_preset = -1;
    float feat_scaling = -1.0f;

    NVSDK_NGX_Result start(const Options& o) {
        if (!g.init()) return 0xBAD00002u;
        return n.init(g, o);
    }

    std::vector<uint8_t> small_in, small_out, small_mv;   // Boost buffers

    NVSDK_NGX_Result process(const Frame& f, int preset, float scaling, unsigned passes, bool recreate, Timings& t) {
        if (passes < 1) passes = 1;
        if (passes > NLX_MAX_PASSES) passes = NLX_MAX_PASSES;
        if ((f.flags & NLX_FLAG_BOOST) && scaling < 0.999f) return process_boost(f, preset, scaling, passes,
                                                                                  recreate, t);
        return process_full(f, preset, scaling, passes, recreate, t);
    }

    // Boost: shrink -> NR at the small size -> add NR's upscaled change to the original.
    NVSDK_NGX_Result process_boost(const Frame& f, int preset, float scaling, unsigned passes, bool recreate,
                                   Timings& t) {
        unsigned ws = ((unsigned)(f.w * scaling + 1.0f)) & ~1u, hs = ((unsigned)(f.h * scaling + 1.0f)) & ~1u;
        if (ws < 64) ws = 64;
        if (hs < 64) hs = 64;
        double t0 = now_ms();
        small_in.resize((size_t)ws * hs * 4);
        small_out.resize((size_t)ws * hs * 4);
        shrink_to_rgba(f, ws, hs, small_in.data());
        Frame sf = f;
        sf.in = small_in.data();
        sf.out = small_out.data();
        sf.w = ws; sf.h = hs;
        sf.fmt = NLX_FMT_RGBA8;
        sf.flags = f.flags & ~(NLX_FLAG_SPLIT | NLX_FLAG_BOOST);
        if ((f.flags & NLX_FLAG_MVEC) && f.mvec) {
            small_mv.resize((size_t)ws * hs * 4);
            shrink_mvec(f, ws, hs, small_mv.data());
            sf.mvec = small_mv.data();
            sf.mvec_scale = (float)ws / (float)f.w;      // full-size pixels -> small-size pixels
        }
        double t1 = now_ms();
        NVSDK_NGX_Result r = process_full(sf, preset, 1.0f, passes, recreate, t);
        if (!NGX_OK(r)) return r;
        double t2 = now_ms();
        add_upscaled_change(f, small_in.data(), small_out.data(), ws, hs);
        t.change = picture_change(f);
        if (f.flags & NLX_FLAG_SPLIT) split_view(f);
        double t3 = now_ms();
        t.upload += (t1 - t0);                // CPU shrink counts as "upload" work
        t.readback += (t3 - t2);              // CPU composite counts as "readback" work
        t.total = t3 - t0;
        return r;
    }

    NVSDK_NGX_Result process_full(const Frame& f, int preset, float scaling, unsigned passes, bool recreate,
                                  Timings& t) {
        if (!pass.ensure(g, f.w, f.h, pass.bgra_texture, passes)) return 0xBAD0000Du;
        if (recreate || n.features.size() != passes || f.w != feat_w || f.h != feat_h || preset != feat_preset ||
            scaling != feat_scaling) {
            NVSDK_NGX_Result r = n.create(g, f.w, f.h, preset, scaling, passes);
            if (!NGX_OK(r)) return r;
            feat_w = f.w; feat_h = f.h; feat_preset = preset; feat_scaling = scaling;
        }
        NVSDK_NGX_Result r = pass.run(g, n, f, t);
        if (format_refused(r) && pass.bgra_texture) {
            nlog("the runtime refused a BGRA8 input (0x%08x): switching to RGBA8 with a CPU swizzle", r);
            pass.cpu_swizzle = true;
            if (!pass.ensure(g, f.w, f.h, false, passes)) return 0xBAD0000Du;
            Frame f2 = f;
            f2.flags |= NLX_FLAG_RESET;
            r = pass.run(g, n, f2, t);
        }
        return r;
    }

    void stop() {
        n.shutdown(g);
        pass.free_all();
    }
};

// ----------------------------------------------------------------------------- PPM helpers (self-test)
static bool read_ppm(const char* path, std::vector<uint8_t>& rgba, unsigned& w, unsigned& h) {
    FILE* fp = fopen(path, "rb");
    if (!fp) { nlog("cannot open %s", path); return false; }
    char magic[3] = {};
    int maxv = 0;
    if (fscanf(fp, "%2s", magic) != 1 || strcmp(magic, "P6") != 0) { fclose(fp); nlog("%s: not a P6 PPM", path); return false; }
    int c;
    auto skip = [&]() { while ((c = fgetc(fp)) != EOF) { if (c == '#') { while ((c = fgetc(fp)) != '\n' && c != EOF) {} } else if (!isspace(c)) { ungetc(c, fp); break; } } };
    skip(); if (fscanf(fp, "%u", &w) != 1) { fclose(fp); return false; }
    skip(); if (fscanf(fp, "%u", &h) != 1) { fclose(fp); return false; }
    skip(); if (fscanf(fp, "%d", &maxv) != 1 || maxv != 255) { fclose(fp); return false; }
    fgetc(fp);
    std::vector<uint8_t> rgb((size_t)w * h * 3);
    size_t got = fread(rgb.data(), 1, rgb.size(), fp);
    fclose(fp);
    if (got != rgb.size()) return false;
    rgba.resize((size_t)w * h * 4);
    for (size_t i = 0; i < (size_t)w * h; i++) {
        rgba[i * 4 + 0] = rgb[i * 3 + 0]; rgba[i * 4 + 1] = rgb[i * 3 + 1];
        rgba[i * 4 + 2] = rgb[i * 3 + 2]; rgba[i * 4 + 3] = 255;
    }
    return true;
}

static bool write_ppm(const char* path, const uint8_t* rgba, unsigned w, unsigned h) {
    FILE* fp = fopen(path, "wb");
    if (!fp) { nlog("cannot write %s", path); return false; }
    fprintf(fp, "P6\n%u %u\n255\n", w, h);
    std::vector<uint8_t> row((size_t)w * 3);
    for (unsigned y = 0; y < h; y++) {
        for (unsigned x = 0; x < w; x++) {
            const uint8_t* p = rgba + ((size_t)y * w + x) * 4;
            row[x * 3] = p[0]; row[x * 3 + 1] = p[1]; row[x * 3 + 2] = p[2];
        }
        fwrite(row.data(), 1, row.size(), fp);
    }
    fclose(fp);
    return true;
}

// A test picture with gradients, hard edges and a few soft round shapes, so a
// neural pass has something to change.
static void synth(std::vector<uint8_t>& rgba, unsigned w, unsigned h, int t) {
    rgba.resize((size_t)w * h * 4);
    for (unsigned y = 0; y < h; y++)
        for (unsigned x = 0; x < w; x++) {
            uint8_t* p = &rgba[((size_t)y * w + x) * 4];
            float fx = (float)x / w, fy = (float)y / h;
            float r = 60 + 120 * fx, gg = 70 + 100 * fy, b = 120 + 80 * (1 - fx);
            if (((x + t * 2) / 64 + y / 64) % 2) { r *= 0.85f; gg *= 0.85f; b *= 0.85f; }
            for (int k = 0; k < 3; k++) {
                float cx = w * (0.25f + 0.25f * k) + 20.0f * k * (t % 10) / 10.0f, cy = h * 0.5f, rad = h * 0.18f;
                float d = ((x - cx) * (x - cx) + (y - cy) * (y - cy)) / (rad * rad);
                if (d < 1.0f) { float s = 1.0f - d; r = r * (1 - s) + 225 * s; gg = gg * (1 - s) + 180 * s; b = b * (1 - s) + 150 * s; }
            }
            p[0] = (uint8_t)(r > 255 ? 255 : r); p[1] = (uint8_t)(gg > 255 ? 255 : gg);
            p[2] = (uint8_t)(b > 255 ? 255 : b); p[3] = 255;
        }
}

// The self-test verdict: stdout for the host, and the log file in case stdout is lost.
static void report(const char* fmt, ...) {
    char buf[1024];
    va_list ap;
    va_start(ap, fmt);
    vsnprintf(buf, sizeof buf, fmt, ap);
    va_end(ap);
    fputs(buf, stdout);
    fflush(stdout);
    if (g_logfile) { fputs(buf, g_logfile); fflush(g_logfile); }
}

// Ask the runtime which model presets it has: create a small feature for each preset value.
// With --ngx-log 2 the runtime logs "Created feature ... preset=N -> name" and "preset N is not
// available ... falling back"; the host reads those lines from the log.
static int run_list_presets(const Options& o) {
    Engine e;
    NVSDK_NGX_Result r = e.start(o);
    if (!NGX_OK(r)) { report("PRESETS stage=init result=0x%08x\n", r); return 3; }
    for (int preset = 0; preset <= 8; preset++) {
        r = e.n.create(e.g, 320, 180, preset, 1.0f, 1);
        report("PRESET %d result=0x%08x\n", preset, r);
        e.n.release_current(e.g);
    }
    e.stop();
    return 0;
}

static int run_selftest(const Options& o, bool probe_only) {
    Engine e;
    NVSDK_NGX_Result r = e.start(o);
    if (!NGX_OK(r)) {
        report("SELFTEST stage=init result=0x%08x\n", r);
        fflush(stdout);
        return 3;
    }
    std::vector<uint8_t> in, out;
    unsigned w = o.w, h = o.h;
    bool from_file = !o.in_ppm.empty();
    if (from_file && !read_ppm(o.in_ppm.c_str(), in, w, h)) return 4;
    if (!from_file) synth(in, w, h, 0);
    out.assign((size_t)w * h * 4, 0);

    Frame f;
    f.in = in.data(); f.out = out.data(); f.w = w; f.h = h; f.fmt = NLX_FMT_RGBA8;
    f.intensity = o.intensity; f.tone = o.tone; f.structure = o.structure; f.skin = o.skin; f.style = o.style;
    for (auto& pp : f.pass) { pp.intensity = o.intensity; pp.tone = o.tone; pp.structure = o.structure;
                              pp.skin = o.skin; pp.style = o.style; }

    int frames = probe_only ? 1 : (o.frames < 1 ? 1 : o.frames);
    double sum = 0, best = 1e9;
    Timings t;
    for (int i = 0; i < frames; i++) {
        if (!from_file && i) synth(in, w, h, i);
        f.flags = i == 0 ? NLX_FLAG_RESET : 0;
        r = e.process(f, o.preset, o.scaling, (unsigned)o.passes, false, t);
        if (!NGX_OK(r)) {
            report("SELFTEST stage=%s frame=%d result=0x%08x\n", e.n.features.empty() ? "create" : "evaluate", i, r);
            fflush(stdout);
            e.stop();
            return 5;
        }
        if (i) { sum += t.total; if (t.total < best) best = t.total; }
        nlog("frame %d: upload %.2f gpu %.2f readback %.2f total %.2f ms", i, t.upload, t.gpu, t.readback, t.total);
    }
    // How much did the pass change the picture? 0 means it did nothing (or wrote nothing).
    double diff = 0;
    size_t zero = 0, n = (size_t)w * h;
    for (size_t i = 0; i < n; i++) {
        const uint8_t* a = &in[i * 4];
        const uint8_t* b = &out[i * 4];
        diff += abs(a[0] - b[0]) + abs(a[1] - b[1]) + abs(a[2] - b[2]);
        if (!b[0] && !b[1] && !b[2]) zero++;
    }
    diff /= (double)n * 3.0;
    if (!o.out_ppm.empty()) write_ppm(o.out_ppm.c_str(), out.data(), w, h);
    report("SELFTEST stage=done result=0x%08x size=%ux%u frames=%d mean_ms=%.2f best_ms=%.2f "
           "mean_abs_diff=%.3f black_fraction=%.4f color=%s\n",
           r, w, h, frames, frames > 1 ? sum / (frames - 1) : t.total, frames > 1 ? best : t.total, diff,
           (double)zero / n, e.pass.bgra_texture ? "BGRA8" : "RGBA8");
    fflush(stdout);
    e.stop();
    return 0;
}

// ----------------------------------------------------------------------------- server mode
static bool read_exact(HANDLE hIn, void* buf, DWORD n) {
    uint8_t* p = (uint8_t*)buf;
    while (n) {
        DWORD got = 0;
        if (!ReadFile(hIn, p, n, &got, nullptr) || got == 0) return false;
        p += got; n -= got;
    }
    return true;
}

static bool write_exact(HANDLE hOut, const void* buf, DWORD n) {
    const uint8_t* p = (const uint8_t*)buf;
    while (n) {
        DWORD put = 0;
        if (!WriteFile(hOut, p, n, &put, nullptr) || put == 0) return false;
        p += put; n -= put;
    }
    return true;
}

static void send_msg(HANDLE hOut, uint32_t type, uint32_t seq, uint32_t result, unsigned w = 0, unsigned h = 0,
                     const float* fl = nullptr) {
    NlxMsg m = {};
    m.magic = NLX_MSG_MAGIC; m.type = type; m.seq = seq; m.result = result; m.w = w; m.h = h;
    if (fl) memcpy(m.f, fl, sizeof m.f);
    write_exact(hOut, &m, sizeof m);
}

static int run_server(const Options& o) {
    // Keep the real stdout for the protocol only. Everything else that writes to "stdout" - NGX's
    // console log, runtimes, the CRT - is pointed at stderr before any of them is loaded.
    // The protocol gets a PRIVATE duplicate of the stdout handle first: _dup2 below closes the
    // handle behind CRT fd 1, which is the original stdout handle itself.
    HANDLE hIn = GetStdHandle(STD_INPUT_HANDLE), hOut = nullptr;
    if (!DuplicateHandle(GetCurrentProcess(), GetStdHandle(STD_OUTPUT_HANDLE), GetCurrentProcess(), &hOut, 0, FALSE,
                         DUPLICATE_SAME_ACCESS)) {
        nlog("DuplicateHandle(stdout) failed (error %lu)", GetLastError());
        return 7;
    }
    SetStdHandle(STD_OUTPUT_HANDLE, GetStdHandle(STD_ERROR_HANDLE));
    fflush(stdout);
    _dup2(_fileno(stderr), _fileno(stdout));
    std::wstring wpath = widen(o.shm.c_str());
    HANDLE file = CreateFileW(wpath.c_str(), GENERIC_READ | GENERIC_WRITE, FILE_SHARE_READ | FILE_SHARE_WRITE,
                              nullptr, OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL, nullptr);
    if (file == INVALID_HANDLE_VALUE) { nlog("cannot open %s (error %lu)", o.shm.c_str(), GetLastError()); return 6; }
    HANDLE map = CreateFileMappingW(file, nullptr, PAGE_READWRITE, 0, 0, nullptr);
    uint8_t* base = map ? (uint8_t*)MapViewOfFile(map, FILE_MAP_ALL_ACCESS, 0, 0, 0) : nullptr;
    if (!base) { nlog("cannot map %s (error %lu)", o.shm.c_str(), GetLastError()); return 6; }
    NlxShmHeader hdr;
    memcpy(&hdr, base, sizeof hdr);
    if (hdr.version < 2) { hdr.slot_stride = 0; hdr.slots = 1; }
    if (hdr.magic != NLX_SHM_MAGIC || hdr.version < 1 || hdr.version > NLX_WIRE_VERSION || hdr.slots < 1) {
        nlog("shared memory header mismatch (magic 0x%08x version %u)", hdr.magic, hdr.version);
        return 6;
    }
    nlog("shared memory %s: max %ux%u, %u slot(s), %llu MB", o.shm.c_str(), hdr.max_w, hdr.max_h, hdr.slots,
         (unsigned long long)(hdr.total >> 20));

    write_exact(hOut, NLX_SYNC, 8);
    Engine e;
    NVSDK_NGX_Result r = e.start(o);
    send_msg(hOut, NLX_HELLO, 0, r, hdr.max_w, hdr.max_h);
    if (!NGX_OK(r)) { nlog("NGX init failed 0x%08x - exiting", r); return 3; }

    PassParams overrides[NLX_MAX_PASSES];
    bool have_override[NLX_MAX_PASSES] = {};
    NlxMsg m;
    while (read_exact(hIn, &m, sizeof m)) {
        if (m.magic != NLX_MSG_MAGIC) { nlog("bad message magic 0x%08x - stream out of step, exiting", m.magic); break; }
        if (m.type == NLX_QUIT) break;
        if (m.type == NLX_PASS) {          // per-pass settings; no reply
            if (m.w < NLX_MAX_PASSES) {
                PassParams& pp = overrides[m.w];
                have_override[m.w] = !(m.flags & 1u);
                pp.intensity = m.f[NLX_P_INTENSITY]; pp.tone = m.f[NLX_P_LOCAL_TONE];
                pp.structure = m.f[NLX_P_LOCAL_STRUCTURE]; pp.skin = m.f[NLX_P_SKIN_STRUCTURE];
                pp.style = (int)m.f[NLX_P_STYLE]; pp.automask = m.f[NLX_P_AUTOMASK] != 0.0f;
                nlog("pass %u: intensity %.2f tone %.2f structure %.2f skin %.2f style %d mask %d%s", m.w,
                     pp.intensity, pp.tone, pp.structure, pp.skin, pp.style, pp.automask,
                     have_override[m.w] ? "" : " (cleared)");
            }
            continue;
        }
        if (m.type != NLX_FRAME) { send_msg(hOut, NLX_ERROR, m.seq, 0xBAD00005u); continue; }
        if (m.w == 0 || m.h == 0 || m.w > hdr.max_w || m.h > hdr.max_h) {
            nlog("frame %u: size %ux%u outside 1..%ux%u", m.seq, m.w, m.h, hdr.max_w, hdr.max_h);
            send_msg(hOut, NLX_ERROR, m.seq, 0xBAD00005u);
            continue;
        }
        Frame f;
        unsigned slot = (m.fmt >> NLX_SLOT_SHIFT) & 0xFFu;
        if (slot >= hdr.slots) {
            nlog("frame %u: slot %u outside 0..%u", m.seq, slot, hdr.slots - 1);
            send_msg(hOut, NLX_ERROR, m.seq, 0xBAD00005u);
            continue;
        }
        uint64_t so = (uint64_t)slot * hdr.slot_stride;
        f.in = base + hdr.in_off + so; f.out = base + hdr.out_off + so; f.mvec = base + hdr.mvec_off + so;
        f.w = m.w; f.h = m.h; f.fmt = m.fmt & NLX_FMT_MASK; f.flags = m.flags;
        f.intensity = m.f[NLX_F_INTENSITY]; f.tone = m.f[NLX_F_LOCAL_TONE];
        f.structure = m.f[NLX_F_LOCAL_STRUCTURE]; f.skin = m.f[NLX_F_SKIN_STRUCTURE];
        f.style = (int)m.f[NLX_F_STYLE];
        for (unsigned k = 0; k < NLX_MAX_PASSES; k++) {
            if (have_override[k]) { f.pass[k] = overrides[k]; continue; }
            PassParams& pp = f.pass[k];
            pp.intensity = f.intensity; pp.tone = f.tone; pp.structure = f.structure; pp.skin = f.skin;
            pp.style = f.style; pp.automask = 1;
        }
        f.mvec_scale = m.f[NLX_F_MVEC_SCALE] > 0 ? m.f[NLX_F_MVEC_SCALE] : 1.0f;
        float scaling = m.f[NLX_F_SCALING_RATIO] > 0 ? m.f[NLX_F_SCALING_RATIO] : 1.0f;
        Timings t;
        unsigned passes = (m.flags >> NLX_PASSES_SHIFT) & NLX_PASSES_MASK;
        f.wipe = (m.flags & NLX_FLAG_SPLIT) && m.result ? (float)m.result / 1000.0f : 0.5f;
        r = e.process(f, (int)m.f[NLX_F_PRESET], scaling, passes, (m.flags & NLX_FLAG_RECREATE) != 0, t);
        float fl[8] = {(float)t.upload, (float)t.gpu, (float)t.readback, (float)t.total, (float)t.change, 0, 0, 0};
        if (!NGX_OK(r)) nlog("frame %u: 0x%08x", m.seq, r);
        send_msg(hOut, NLX_DONE, m.seq, r, m.w, m.h, fl);
    }
    nlog("host closed the stream - shutting down");
    e.stop();
    UnmapViewOfFile(base);
    CloseHandle(map);
    CloseHandle(file);
    return 0;
}

// Ending the process: once NGX is shut down, skip the DLL-unload phase of a normal exit,
// where third-party runtimes have crashed under Wine (exit code 0xC0000005 after a good run).
static int finish(int code) {
    nlog("exit %d", code);
    if (g_logfile) fflush(g_logfile);
    fflush(stdout);
    fflush(stderr);
    TerminateProcess(GetCurrentProcess(), (UINT)code);
    return code;
}

int main(int argc, char** argv) {
    Options o;
    if (!parse_args(argc, argv, o)) {
        fprintf(stderr, "usage: nlx_nr.exe --shm <Z:\\dev\\shm\\file> | --selftest [--in a.ppm --out b.ppm] | --probe\n"
                        "       [--dll-dir <dir>]... [--appdata <dir>] [--ngx-dll name] [--init-api auto|projectid|ext]\n"
                        "       [--init-order version-first|info-first] [--ngx-log 0|1|2] [--log file]\n");
        return 2;
    }
    if (!o.log_path.empty()) g_logfile = fopen(o.log_path.c_str(), "a");
    nlog("NeuralLinx NR helper %s", NLX_HELPER_VERSION);
    if (o.list_presets) return finish(run_list_presets(o));
    if (o.selftest || o.probe) return finish(run_selftest(o, o.probe));
    return finish(run_server(o));
}
