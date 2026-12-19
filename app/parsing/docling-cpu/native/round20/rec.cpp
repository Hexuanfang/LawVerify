// SPDX-License-Identifier: MIT
// 仅用于固定的 PP-OCRv6 rec small 分块图。使用宿主 ORT 线程池。
#include <onnxruntime_c_api.h>
#include <immintrin.h>
#include <algorithm>
#include <cstdint>
#include <intrin.h>
#include <new>
#include <cstring>
#include <mutex>
#include "../round17/variant.h"

namespace {
enum Kind { Mlp, Skip, GatedMlp };
struct State { const OrtApi* api; Kind kind; size_t count; };
struct Tensor {
    int64_t shape[4]{};
    const float* data{};
    bool matches(int64_t c, int64_t h, int64_t w) const {
        return shape[0]==1 && shape[1]==c && shape[2]==h && shape[3]==w;
    }
};
struct Work {
    Tensor input[10];
    float* dst{};
    size_t h{},w{},c{};
    Kind kind;
};
#include "../round17/mlp.h"



#define CHECK(expr) do { if (auto* error=(expr)) return error; } while (false)

OrtStatus* read_tensor(const OrtApi& api, OrtKernelContext* ctx, size_t i, Tensor& t) {
    const OrtValue* v=nullptr;
    CHECK(api.KernelContext_GetInput(ctx,i,&v));
    if(!v) return api.CreateStatus(ORT_INVALID_ARGUMENT,"missing input");
    OrtTensorTypeAndShapeInfo* info=nullptr;
    CHECK(api.GetTensorTypeAndShape(v,&info));
    size_t rank=0;
    OrtStatus* status=api.GetDimensionsCount(info,&rank);
    if(!status && rank==4) status=api.GetDimensions(info,t.shape,4);
    api.ReleaseTensorTypeAndShapeInfo(info);
    if(status) return status;
    if(rank!=4) return api.CreateStatus(ORT_INVALID_ARGUMENT,"expected rank 4");
    for(auto n:t.shape)
        if(n<1 || n>32768) return api.CreateStatus(ORT_INVALID_ARGUMENT,"dimension out of range");
    void* p=nullptr;
    CHECK(api.GetTensorMutableData(const_cast<OrtValue*>(v),&p));
    t.data=static_cast<const float*>(p);
    return nullptr;
}

bool validate(Work& j) {
    const auto* t=j.input;
    const auto* shape=t[0].shape;
    const int64_t n=shape[0],c=shape[1],h=shape[2],w=shape[3];
    const int64_t mid=t[1].shape[0],out=t[3].shape[0];
    if(n>6 || h>48 || w>8192 || n*h*w>262144 ||
       (c!=96 && c!=192 && c!=384) || mid!=2*c ||
       (out!=c && !(j.kind==Mlp && out==mid && out<=384)) ||
       n*h*w*out>67108864) return false;
    j.h=h;j.w=w;j.c=out;
    return t[1].shape[1]==c && t[1].shape[2]==1 && t[1].shape[3]==1 &&
           t[3].shape[1]==mid && t[3].shape[2]==1 && t[3].shape[3]==1 &&
           t[2].matches(mid,1,1) && t[4].matches(out,1,1) &&
           (j.kind!=GatedMlp || (t[5].shape[0]==n && t[5].shape[1]==c &&
                  t[5].shape[2]==1 && t[5].shape[3]==1));
}

#include "collapse.h"

// 严格按批内原位置处理。单行不足四个像素时只在局部补齐。
void line_tile(void* opaque,size_t chunk) {
    const auto& j=*static_cast<Work*>(opaque);
    const size_t area=j.h*j.w, tiles=(area+Tile-1)/Tile;
    const size_t batch=chunk/tiles, start=(chunk%tiles)*Tile;
    const size_t count=std::min(Tile,area-start), n=(count+3)&~size_t(3);
    const size_t cin=j.input[0].shape[1];
    const auto* src=j.input[0].data+batch*cin*area+start*8;
    auto* dst=j.dst+batch*j.c*area+start*8;
    Work tmp=j;
    tmp.input[0].data=src;tmp.dst=dst;
    if(j.kind==GatedMlp)tmp.input[5].data+=batch*cin;
    size_t pivot=0;
    auto skip=repeated(j,src,count,pivot);
    if(skip){reduced(tmp,count,pivot,skip);return;}
    if((j.kind!=GatedMlp || cin<=192) && count==n){
        mlp_tile(tmp,0,n);
        return;
    }
    alignas(64) float gate[Tile*384],out[Tile*384];
    const bool gated=j.kind==GatedMlp;
    for(size_t k=0;k<cin;k+=8){
        auto gain=gated?_mm256_loadu_ps(j.input[5].data+batch*cin+k):_mm256_set1_ps(1.f);
        for(size_t u=0;u<count;++u){
            auto a=_mm256_loadu_ps(src+k*area+u*8);
            _mm256_store_ps(gate+k*n+8*u,gated?_mm256_mul_ps(gain,a):a);
        }
        for(size_t u=count;u<n;++u)_mm256_store_ps(gate+k*n+8*u,_mm256_setzero_ps());
    }
    tmp.input[0].data=gate;tmp.dst=out;tmp.h=1;tmp.w=n;
    if(gated)tmp.kind=Mlp;
    mlp_tile(tmp,0,n);
    for(size_t k=0;k<j.c;k+=8)
        for(size_t u=0;u<count;++u){
            auto a=_mm256_load_ps(out+k*n+8*u);
            if(gated)a=_mm256_add_ps(_mm256_load_ps(gate+k*n+8*u),a);
            _mm256_storeu_ps(dst+k*area+8*u,a);
        }
}

OrtStatus* ORT_API_CALL compute(void* context,OrtKernelContext* ctx) {
    const auto& state=*static_cast<const State*>(context);
    const auto& api=*state.api;
    Work job{};
    job.kind=state.kind;
    for(size_t i=0;i<state.count;++i) CHECK(read_tensor(api,ctx,i,job.input[i]));
    if(!validate(job)) return api.CreateStatus(ORT_INVALID_ARGUMENT,"unexpected NCHWc dimensions");
    OrtValue* v=nullptr;
    const int64_t dims[]={job.input[0].shape[0],int64_t(job.c),int64_t(job.h),int64_t(job.w)};
    CHECK(api.KernelContext_GetOutput(ctx,0,dims,4,&v));
    void* data=nullptr;
    CHECK(api.GetTensorMutableData(v,&data));
    job.dst=static_cast<float*>(data);
    return api.KernelContext_ParallelFor(ctx,line_tile,job.input[0].shape[0]*((job.h*job.w+Tile-1)/Tile),0,&job);
}

struct Op:OrtCustomOp {
    const char* name;
    Kind kind;
    size_t count;
    Op(const char* n,Kind k,size_t num):OrtCustomOp{},name(n),kind(k),count(num){
        version=ORT_API_VERSION;
        GetName=[](const OrtCustomOp* op){return static_cast<const Op*>(op)->name;};
        GetExecutionProviderType=[](const OrtCustomOp*){return "CPUExecutionProvider";};
        GetInputType=GetOutputType=[](const OrtCustomOp*,size_t){return ONNX_TENSOR_ELEMENT_DATA_TYPE_FLOAT;};
        GetInputTypeCount=[](const OrtCustomOp* op){return static_cast<const Op*>(op)->count;};
        GetOutputTypeCount=[](const OrtCustomOp*){return size_t{1};};
        GetInputCharacteristic=GetOutputCharacteristic=[](const OrtCustomOp*,size_t){return INPUT_OUTPUT_REQUIRED;};
        GetInputMemoryType=[](const OrtCustomOp*,size_t){return OrtMemTypeDefault;};
        CreateKernelV2=[](const OrtCustomOp* p,const OrtApi* a,const OrtKernelInfo*,void** out)->OrtStatus* {
            const auto* op=static_cast<const Op*>(p);
            *out=new(std::nothrow) State{a,op->kind,op->count};
            return *out?nullptr:a->CreateStatus(ORT_FAIL,"no kernel memory");
        };
        KernelComputeV2=compute;
        KernelDestroy=[](void* p){delete static_cast<State*>(p);};
    }
};
struct Registry {
    OrtCustomOpDomain* domain{};
    const OrtApi* api;
    explicit Registry(const OrtApi* a):api(a) {}
    ~Registry(){ if(domain) api->ReleaseCustomOpDomain(domain); }
};
}

extern "C" __declspec(dllexport) OrtStatus* ORT_API_CALL RegisterCustomOps(OrtSessionOptions* opts,const OrtApiBase* base) {
    const OrtApi* api=base->GetApi(ORT_API_VERSION);
    static Op ops[]={{"Mlp",Mlp,5},{"Skip",Skip,5},{"GatedMlp",GatedMlp,6}};
    static std::mutex lock;
    std::lock_guard<std::mutex> guard(lock);
    static Registry registry(api);
    if(!registry.domain) {
        OrtCustomOpDomain* d=nullptr;
        CHECK(api->CreateCustomOpDomain("docling.rec19",&d));
        for(auto& op:ops){
            if(auto* e=api->CustomOpDomain_Add(d,&op)){
                api->ReleaseCustomOpDomain(d);
                return e;
            }
        }
        registry.domain=d;
    }
    return api->AddCustomOpDomain(opts,registry.domain);
}

