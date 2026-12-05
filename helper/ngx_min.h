// Minimal NGX declarations for NeuralLinx's helper.
//
// Types and values follow NVIDIA's public DLSS SDK headers (nvsdk_ngx_defs.h,
// nvsdk_ngx.h, github.com/NVIDIA/DLSS). They are restated here so the helper
// builds with MinGW alone; nothing is linked from NVIDIA's MSVC static libraries.
// All NGX functions are resolved at run time from the driver's NGX DLL.
#pragma once
#include <stdint.h>
#include <wchar.h>

struct ID3D12Device;
struct ID3D12GraphicsCommandList;
struct ID3D12Resource;

// The SDK's NVSDK_NGX_Result is a 32-bit enum; a plain uint32_t has the same ABI.
typedef uint32_t NVSDK_NGX_Result;
enum : uint32_t { NVSDK_NGX_Result_Success = 0x1u, NVSDK_NGX_Result_Fail = 0xBAD00000u };
#define NGX_OK(r) (((r) & 0xFFF00000u) != 0xBAD00000u)

// Feature 18 is listed as "Reserved18" in the public header; the NR runtime
// (nvngx_dlssnr.dll) implements it.
enum { NGX_FEATURE_SUPER_SAMPLING = 1, NGX_FEATURE_NEURAL_RENDERING = 18 };

enum { NVSDK_NGX_ENGINE_TYPE_CUSTOM = 0 };
enum { NVSDK_NGX_Version_API = 0x0000015 };

typedef enum NVSDK_NGX_Logging_Level {
    NVSDK_NGX_LOGGING_LEVEL_OFF = 0,
    NVSDK_NGX_LOGGING_LEVEL_ON,
    NVSDK_NGX_LOGGING_LEVEL_VERBOSE,
} NVSDK_NGX_Logging_Level;

typedef void (*NVSDK_NGX_AppLogCallback)(const char* message, NVSDK_NGX_Logging_Level level, int sourceComponent);

typedef struct NVSDK_NGX_PathListInfo {
    wchar_t const* const* Path;
    unsigned int Length;
} NVSDK_NGX_PathListInfo;

typedef struct NVSDK_NGX_LoggingInfo {
    NVSDK_NGX_AppLogCallback LoggingCallback;
    NVSDK_NGX_Logging_Level MinimumLoggingLevel;
    bool DisableOtherLoggingSinks;
} NVSDK_NGX_LoggingInfo;

typedef struct NVSDK_NGX_FeatureCommonInfo {
    NVSDK_NGX_PathListInfo PathListInfo;
    void* InternalData;
    NVSDK_NGX_LoggingInfo LoggingInfo;
} NVSDK_NGX_FeatureCommonInfo;

typedef struct NVSDK_NGX_Handle NVSDK_NGX_Handle;
typedef struct NVSDK_NGX_Parameter NVSDK_NGX_Parameter;   // opaque: see NgxParams below

// Function pointer types for the DLL EXPORTS. The public header's inline API
// takes (..., InFeatureInfo = nullptr, InSDKVersion = API); the exported entry
// points the SDK's static library forwards to take the SDK version BEFORE the
// feature info. NeuralLinx calls the exports, so "version first" is the
// default; --init-order=info-first flips it if a driver ever disagrees.
typedef NVSDK_NGX_Result (*PFN_Init_ProjectID)(const char* projectId, int engineType, const char* engineVersion,
                                               const wchar_t* appDataPath, ID3D12Device* dev,
                                               int sdkVersion, const NVSDK_NGX_FeatureCommonInfo* info);
typedef NVSDK_NGX_Result (*PFN_Init_ProjectID_InfoFirst)(const char* projectId, int engineType,
                                               const char* engineVersion, const wchar_t* appDataPath,
                                               ID3D12Device* dev, const NVSDK_NGX_FeatureCommonInfo* info,
                                               int sdkVersion);
typedef NVSDK_NGX_Result (*PFN_Init_Ext)(unsigned long long appId, const wchar_t* appDataPath, ID3D12Device* dev,
                                         int sdkVersion, const NVSDK_NGX_FeatureCommonInfo* info);
typedef NVSDK_NGX_Result (*PFN_Init_Ext_InfoFirst)(unsigned long long appId, const wchar_t* appDataPath,
                                         ID3D12Device* dev, const NVSDK_NGX_FeatureCommonInfo* info,
                                         int sdkVersion);
typedef NVSDK_NGX_Result (*PFN_Shutdown1)(ID3D12Device* dev);
typedef NVSDK_NGX_Result (*PFN_AllocParams)(NVSDK_NGX_Parameter** out);
typedef NVSDK_NGX_Result (*PFN_DestroyParams)(NVSDK_NGX_Parameter* p);
typedef NVSDK_NGX_Result (*PFN_CreateFeature)(ID3D12GraphicsCommandList* cl, int feature,
                                              NVSDK_NGX_Parameter* params, NVSDK_NGX_Handle** out);
typedef NVSDK_NGX_Result (*PFN_ReleaseFeature)(NVSDK_NGX_Handle* h);
typedef NVSDK_NGX_Result (*PFN_EvaluateFeature)(ID3D12GraphicsCommandList* cl, const NVSDK_NGX_Handle* h,
                                                const NVSDK_NGX_Parameter* params, void* progressCallback);

// NVSDK_NGX_Parameter is a C++ interface built by MSVC. MSVC lays out
// overloaded virtual functions in REVERSE declaration order within each
// overload group, while GCC keeps declaration order, so calling the header's
// virtuals from a GCC build lands in the wrong method (e.g. Set(ID3D12Resource*)
// in Set(float)). NeuralLinx therefore calls the MSVC vtable slots directly.
//
// Declaration order in nvsdk_ngx_params.h:
//   Set(ull) Set(float) Set(double) Set(uint) Set(int) Set(ID3D11Resource*) Set(ID3D12Resource*) Set(void*)
//   Get(ull*) ... Get(void**)   Reset()
// MSVC slots (reverse within each group):
enum {
    NGXP_SET_VOIDP = 0, NGXP_SET_D3D12 = 1, NGXP_SET_D3D11 = 2, NGXP_SET_I = 3,
    NGXP_SET_UI = 4, NGXP_SET_D = 5, NGXP_SET_F = 6, NGXP_SET_ULL = 7,
    NGXP_GET_VOIDP = 8, NGXP_GET_D3D12 = 9, NGXP_GET_D3D11 = 10, NGXP_GET_I = 11,
    NGXP_GET_UI = 12, NGXP_GET_D = 13, NGXP_GET_F = 14, NGXP_GET_ULL = 15,
    NGXP_RESET = 16,
};

struct NgxParams {
    NVSDK_NGX_Parameter* p = nullptr;
    void** vt() const { return *reinterpret_cast<void***>(p); }
    void setI(const char* n, int v) const {
        reinterpret_cast<void (*)(void*, const char*, int)>(vt()[NGXP_SET_I])(p, n, v);
    }
    void setUI(const char* n, unsigned v) const {
        reinterpret_cast<void (*)(void*, const char*, unsigned)>(vt()[NGXP_SET_UI])(p, n, v);
    }
    void setF(const char* n, float v) const {
        reinterpret_cast<void (*)(void*, const char*, float)>(vt()[NGXP_SET_F])(p, n, v);
    }
    void setRes(const char* n, ID3D12Resource* r) const {
        reinterpret_cast<void (*)(void*, const char*, ID3D12Resource*)>(vt()[NGXP_SET_D3D12])(p, n, r);
    }
    void setPtr(const char* n, void* v) const {
        reinterpret_cast<void (*)(void*, const char*, void*)>(vt()[NGXP_SET_VOIDP])(p, n, v);
    }
    NVSDK_NGX_Result getI(const char* n, int* v) const {
        return reinterpret_cast<NVSDK_NGX_Result (*)(void*, const char*, int*)>(vt()[NGXP_GET_I])(p, n, v);
    }
    void reset() const { reinterpret_cast<void (*)(void*)>(vt()[NGXP_RESET])(p); }
};
