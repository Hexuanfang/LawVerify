// SPDX-License-Identifier: MIT
// 仅用于固定的 PP-OCRv6 small 分块图。使用宿主 ORT 线程池。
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
enum Kind { Gate, First, Merge, Mlp, Skip, Head, Stem, GatedMlp, FusePyramid, SparseGate, SparseSkip, Filter, MergeFilter };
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
#include "../round17/spatial.h"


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

bool validate(Work& job) {
    const Tensor* t=job.input;
    const auto& shape=t[job.kind==FusePyramid ? 6:0].shape;
    const int64_t h=shape[2],w=shape[3],c=shape[1];
    job.h=h; job.w=w; job.c=c;
    if(shape[0]!=1 || h*w>8388608 || c*h*w>134217728) return false;
    if(job.kind==Filter || job.kind==MergeFilter){
        job.c=24;
        return c==96 && w%4==0 && h%2==0 && t[1].matches(4704,1,1) &&
            t[2].matches(96,1,1) && t[3].matches(2304,1,1) &&
            (job.kind==Filter || (t[4].matches(96,1,1) && t[5].matches(96,h/2,w/2)));
    }
    if(job.kind==SparseGate || job.kind==SparseSkip){
        const int64_t mid=job.kind==SparseGate?624:312;
        return c==384 && t[1].shape[0]==mid && t[1].shape[1]==384 &&
            t[1].shape[2]==1 && t[1].shape[3]==1 && t[2].matches(mid,1,1) &&
            t[3].shape[0]==384 && t[3].shape[1]==mid && t[3].shape[2]==1 &&
            t[3].shape[3]==1 && t[4].matches(384,1,1) &&
            (job.kind!=SparseGate || t[5].matches(384,1,1));
    }
    if(job.kind==Stem) {
        job.h=h/2; job.w=w/2;
        return c==24 && !(h%2) && !(w%8) && t[1].matches(1536,1,1) &&
            t[2].matches(16,1,1) && t[3].matches(1536,1,1) && t[4].matches(24,1,1) &&
            t[5].matches(10368,1,1) && t[6].matches(24,1,1);
    }
    if(job.kind==Head) {
        job.c=1; job.h=4*h; job.w=4*w;
        return c==24 && h%8==0 && w%8==0 && t[1].matches(2304,1,1)
            && t[2].matches(96,1,1) && t[3].matches(96,1,1) && t[4].matches(1,1,1);
    }
    if(job.kind==Mlp || job.kind==Skip || job.kind==GatedMlp) {
        int64_t mid=t[1].shape[0], out=t[3].shape[0];
        job.c=out;
        return c%8==0 && c<=192 && mid%24==0 && mid<=384 && out%24==0 &&
            out<=384 && out*h*w<=134217728 && (h*w)%4==0 &&
            (job.kind==Mlp || c==out) &&
            (job.kind!=GatedMlp || t[5].matches(c,1,1)) &&
            t[1].shape[1]==c && t[1].shape[2]==1 && t[1].shape[3]==1 &&
            t[3].shape[1]==mid && t[3].shape[2]==1 && t[3].shape[3]==1 &&
            t[2].matches(mid,1,1) && t[4].matches(out,1,1);
    }
    if(job.kind==FusePyramid) {
        if(c!=24 || h%8 || w%8 || 96*h*w>134217728) return false;
        for(int j=0;j<4;++j) {
            const int s=8>>j;
            if(!t[2*j].matches(24,h/s,w/s) || !t[2*j+1].matches(24,1,1)) return false;
        }
        return t[8].matches(20736,1,1) && t[9].matches(24,1,1);

    }
    if(c%8 || c>384 || !t[1].matches(c,1,1)) return false;
    return job.kind!=Merge || (!(w%2) && !(h%2) && t[2].matches(c,h/2,w/2));
}

inline __m256 gated(__m256 x,__m256 gain) {
    // 原始网络必须在乘法后单独舍入。禁止将乘加折叠为 FMA。
    const __m256 product=_mm256_mul_ps(x,gain);
    return _mm256_add_ps(x,product);
}

#include "sparse.h"
#include "filter.h"

void transform(void* opaque,size_t row) {
    const auto& j=*static_cast<Work*>(opaque);
    const auto w=j.w,h=j.h;
    const size_t block=row/h;
    const size_t offset=row*w*8;
    const float* src=j.input[0].data+offset;
    const __m256 scale=_mm256_loadu_ps(j.input[1].data+8*block);
    float* dst=j.dst+offset;
    if(j.kind==Merge) {
        const float* small=j.input[2].data+(row/2)*(w/2)*8;
        for(size_t x=0;x<w;x+=2) {
            const auto up=_mm256_loadu_ps(small+4*x);
            const auto a=gated(_mm256_loadu_ps(src+8*x),scale);
            const auto b=gated(_mm256_loadu_ps(src+8*x+8),scale);
            _mm256_storeu_ps(dst+8*x,_mm256_add_ps(a,up));
            _mm256_storeu_ps(dst+8*x+8,_mm256_add_ps(b,up));
        }
    } else if(j.kind==Gate) {
        for(size_t x=0;x<w;++x)
            _mm256_storeu_ps(dst+8*x,_mm256_mul_ps(_mm256_loadu_ps(src+8*x),scale));
    } else {
        for(size_t x=0;x<w;++x)
            _mm256_storeu_ps(dst+8*x,gated(_mm256_loadu_ps(src+8*x),scale));
    }
}

void pyramid_conv(void* opaque,size_t chunk) {
    const auto& j=*static_cast<Work*>(opaque);
    const size_t nx=(j.w+SW-1)/SW;
    const size_t x0=(chunk%nx)*SW,y0=(chunk/nx)*SH;
    const size_t width=std::min(SW,j.w-x0),height=std::min(SH,j.h-y0);
    const size_t left=x0==0,end=width+2-(x0+width==j.w);
    auto* out=j.dst+(y0*j.w+x0)*8;
    alignas(64) float stripe[(SH+2)*Pitch*8];
    uint32_t same=~1u;
    for(size_t b=0;b<12;++b){
        const size_t level=b/3,scale=8>>level;
        const auto* in=j.input[2*level].data+(b%3)*(j.h/scale)*(j.w/scale)*8;
        auto gain=_mm256_loadu_ps(j.input[2*level+1].data+(b%3)*8);
        for(size_t r=0;r<height+2;++r){
            auto* dst=stripe+r*Pitch*8;
            if(y0+r==0 || y0+r>j.h){std::memset(dst,0,(width+2)*32);continue;}
            if(r && (y0+r-1)%scale){
                std::memcpy(dst,dst-Pitch*8,(width+2)*32);
                continue;
            }
            const auto* row=in+((y0+r-1)/scale)*(j.w/scale)*8;
            if(left) _mm256_store_ps(dst,_mm256_setzero_ps());
            if(end<width+2) _mm256_store_ps(dst+end*8,_mm256_setzero_ps());
            for(size_t c=left;c<end;){
                auto v=_mm256_loadu_ps(row+((x0+c-1)/scale)*8);
                const size_t stop=std::min(end,c+scale-((x0+c-1)&(scale-1)));
                auto value=gated(v,gain);
                do { _mm256_store_ps(dst+c*8,value); } while(++c<stop);
            }
        }
        spatial<3,3,1,true>(stripe,12,j.input[8].data,j.input[9].data,out,
                            height,width,j.w,j.w*j.h*8,b,y0,scale,&same);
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
    const int64_t dims[]={1,int64_t(job.c),int64_t(job.h),int64_t(job.w)};
    CHECK(api.KernelContext_GetOutput(ctx,0,dims,4,&v));
    void* data=nullptr;
    CHECK(api.GetTensorMutableData(v,&data));
    job.dst=static_cast<float*>(data);
    if(job.kind==SparseGate || job.kind==SparseSkip)
        return api.KernelContext_ParallelFor(ctx,sparse,(job.h*job.w+Stripe-1)/Stripe,0,&job);
    if(job.kind==Filter || job.kind==MergeFilter)
        return api.KernelContext_ParallelFor(ctx,filter,((job.h+FH-1)/FH)*((job.w+FW-1)/FW),0,&job);
    if(job.kind==Stem || job.kind==FusePyramid)
        return api.KernelContext_ParallelFor(ctx,job.kind==Stem?stem:pyramid_conv,((job.h+SH-1)/SH)*((job.w+SW-1)/SW),0,&job);
    if(job.kind==Head)
        return api.KernelContext_ParallelFor(ctx,head,(job.h/4)*((job.w/4+Tile-1)/Tile),0,&job);
    if(job.kind==Mlp || job.kind==Skip || job.kind==GatedMlp)
        return api.KernelContext_ParallelFor(ctx,mlp,mlp_jobs(job),0,&job);
    return api.KernelContext_ParallelFor(ctx,transform,(job.c/8)*job.h,0,&job);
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
    static Op ops[]={{"SparseGate",SparseGate,6},{"SparseSkip",SparseSkip,5},
                     {"Filter",Filter,4},{"MergeFilter",MergeFilter,6},{"Stem",Stem,7},{"Gate",Gate,2},{"First",First,2},{"Merge",Merge,3},
                     {"FusePyramid",FusePyramid,10},
                     {"Mlp",Mlp,5},{"Skip",Skip,5},{"Head",Head,5},{"GatedMlp",GatedMlp,6}};
    static std::mutex lock;
    std::lock_guard<std::mutex> guard(lock);
    static Registry registry(api);
    if(!registry.domain) {
        OrtCustomOpDomain* d=nullptr;
        CHECK(api->CreateCustomOpDomain("docling.cpu16",&d));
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

