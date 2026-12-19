// SPDX-License-Identifier: MIT
// 仅用于固定的 PP-OCRv6 det small 分块图。使用宿主 ORT 线程池。
#include <onnxruntime_c_api.h>
#include <immintrin.h>
#include <algorithm>
#include <cstdint>
#include <intrin.h>
#include <new>
#include <cstring>
#include <mutex>


namespace {
enum Kind { Front };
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
// SPDX-License-Identifier: MIT
// 用输入通道块、核行、核列、输入通道、输出通道顺序存储权重。
// 一次计算 4 个空间位置。每组 8 个输入通道单独累加后与前一组相加。

constexpr size_t SW=32, SH=8, Pitch=SW*2+8;
constexpr size_t Plane=Pitch*(SH*2+3)*8;

template<int Blocks,int K,int Step,bool Single=false>
void spatial(const float* x, size_t channels, const float* kernel, const float* bias,
             float* dest, size_t rows, size_t cols, size_t dstPitch, size_t dstPlane,
             size_t base=0,size_t y0=0,size_t scale=1, uint32_t* prior=nullptr) {
    static_assert(2*SH+2<=32);
    uint32_t mask=Single ? *prior : ~1u;
    const auto zero=_mm256_setzero_ps();
    for(size_t cb=base;cb<(Single?base+1:channels);++cb){
        const float* k0=kernel+cb*K*K*8*Blocks*8;
        for(size_t y=0;y<rows;++y){
            const float* in=x+(Single?0:cb*Plane)+y*Step*Pitch*8;
            // 掩码跨输入通道块传递。任何一个窗口不同，后面的通道块都必须重新计算。
            const uint32_t bit=1u<<y;
            if(mask&bit){
                const size_t local=(y+y0)%scale;
                if(local<2 || local+1>=scale){
                    constexpr size_t rowStep=Step*Pitch*8;
                    for(size_t r=0;r<K;++r){
                        const auto* line=in+r*Pitch*8;
                        if(std::memcmp(line,line-rowStep,((cols-1)*Step+K)*32)){
                            mask&=~bit;
                            break;
                        }
                    }
                }
                if(mask&bit){
                    for(size_t b=0;b<Blocks;++b){
                        auto* out=dest+b*dstPlane+y*dstPitch*8;
                        std::memcpy(out,out-dstPitch*8,cols*32);
                    }
                    continue;
                }
            }
            for(size_t col=0;col<cols;col+=4){
                __m256 a0=zero,a1=zero,a2=zero,a3=zero,b0=zero,b1=zero,b2=zero,b3=zero;
                __m256 c0=zero,c1=zero,c2=zero,c3=zero;
                for(size_t r=0;r<K;++r){
                    const auto* src=in+(r*Pitch+col*Step)*8;
                    const auto* f=k0+r*K*8*Blocks*8;
                    for(size_t u=0;u<K*8;++u){
                        const auto* p=f+u*Blocks*8;
                        auto wa=_mm256_loadu_ps(p),wb=_mm256_loadu_ps(p+8);
                        auto wc=zero;
                        if constexpr(Blocks==3) wc=_mm256_loadu_ps(p+16);
#define STEP(P) {auto v=_mm256_broadcast_ss(src+u+Step*8*P); \
                        a##P=_mm256_fmadd_ps(wa,v,a##P); b##P=_mm256_fmadd_ps(wb,v,b##P); \
                        if constexpr(Blocks==3)c##P=_mm256_fmadd_ps(wc,v,c##P);}
                        STEP(0) STEP(1) STEP(2) STEP(3)
#undef STEP
                    }
                }
                float* z=dest+(y*dstPitch+col)*8;
#define FIN(A,B,P) {float* out=z+B*dstPlane+P*8; \
                if(cb) A##P=_mm256_add_ps(A##P,_mm256_loadu_ps(out)); \
                if(cb+1==channels) A##P=_mm256_max_ps(zero,_mm256_add_ps(A##P,_mm256_loadu_ps(bias+B*8))); \
                _mm256_storeu_ps(out,A##P);}
#define GROUP(A,B) FIN(A,B,0) FIN(A,B,1) FIN(A,B,2) FIN(A,B,3)
                GROUP(a,0) GROUP(b,1)
                if constexpr(Blocks==3){GROUP(c,2)}
#undef GROUP
#undef FIN
            }
        }
    }
    if constexpr(Single)*prior=mask;
}

// 和 MLAS 输入层一致。每个通道先完成 9 次 FMA，再加前一通道结果。
inline void init_patch(const Work& j,float* input,size_t y0,size_t x0,size_t top,size_t left,size_t copy,size_t m,size_t validRows,bool& flat){
    const int ih=int(j.h)*4, iw=int(j.w)*4;
    auto pixels=reinterpret_cast<const uint8_t*>(j.input[0].data);
    auto weights=j.input[7].data;
    auto bias=j.input[8].data;
    auto lut=j.input[9].data;
    const auto zero=_mm256_setzero_ps();
    constexpr int length=2*Pitch+8;
    const int xStart=4*int(x0)+2*int(left)-3;
    int lo=std::max(0,-xStart),hi=std::min(2*int(copy)+1,iw-xStart);
    alignas(64) float lines[3][3][length];
    for(size_t r=0;r<m;r++){
        int yy=4*int(y0)+int(2*r)-3;
        float* out=input+r*Pitch*8;
        if(r<top || r>=validRows){
            for(int b=0;b<3;b++)std::memset(out+b*Plane,0,Pitch*32);
            continue;
        }
        if(r>top && yy>=2){
            auto p=pixels+3*(yy*iw+xStart+lo);
            if(!std::memcmp(p,p-6*iw,(hi-lo)*3) && !std::memcmp(p+3*iw,p-3*iw,(hi-lo)*3) && !std::memcmp(p+6*iw,p,(hi-lo)*3)){
                for(int b=0;b<3;b++)std::memcpy(out+b*Plane,out+b*Plane-Pitch*8,Pitch*32);
                continue;
            }
        }
        if(r>top)flat=false;
        if(r==top || yy<2){
            for(int c=0;c<3;c++)std::memset(lines[c][0],0,sizeof(lines[c][0]));
        }
        for(int k=0;k<3;k++){
            const int y=yy+k;
            if(y<0 || y>=ih){
                for(int c=0;c<3;c++)std::memset(lines[c][k],0,sizeof(lines[c][k]));
                continue;
            }
            const auto row=pixels+3*(y*iw+xStart+lo);
            if(lo)for(int c=0;c<3;c++)lines[c][k][0]=0;
            for(int x=lo;x<hi;x++){
                auto p=row+3*(x-lo);
                lines[0][k][x]=lut[p[0]];
                lines[1][k][x]=lut[256+p[1]];
                lines[2][k][x]=lut[512+p[2]];
            }
            for(int c=0;c<3;c++)std::memset(lines[c][k]+hi,0,8*sizeof(float));
        }
        // 缓冲区中的多余位置在本行末尾归零。左侧不足一列时只写有效卷积位置。
        const int count=(int(copy)+3)&~3;
        for(int c=0;c<3;c++){
            for(int u=0;u<count;u+=4){
                __m256 a0=zero,a1=zero,a2=zero,a3=zero;
                __m256 b0=zero,b1=zero,b2=zero,b3=zero;
                __m256 d0=zero,d1=zero,d2=zero,d3=zero;
                for(int k=0;k<3;k++)for(int h=0;h<3;h++){
                    const auto w=weights+24*(9*c+3*k+h);
                    const auto src=lines[c][k]+u*2+h;
                    auto wa=_mm256_loadu_ps(w),wb=_mm256_loadu_ps(w+8),wd=_mm256_loadu_ps(w+16);
#define FM(P) {auto v=_mm256_broadcast_ss(src+2*P);a##P=_mm256_fmadd_ps(v,wa,a##P);b##P=_mm256_fmadd_ps(v,wb,b##P);d##P=_mm256_fmadd_ps(v,wd,d##P);}
                    FM(0) FM(1) FM(2) FM(3)
#undef FM
                }
#define PUT(A,B,P) {auto q=out+B*Plane+(u+left+P)*8; if(c)A##P=_mm256_add_ps(A##P,_mm256_load_ps(q)); if(c==2) A##P=_mm256_max_ps(zero,_mm256_add_ps(A##P,_mm256_loadu_ps(bias+B*8)));_mm256_store_ps(q,A##P);}
#define BLOCK(A,B) PUT(A,B,0) PUT(A,B,1) PUT(A,B,2) PUT(A,B,3)
                BLOCK(a,0) BLOCK(b,1) BLOCK(d,2)
#undef PUT
#undef BLOCK
            }
        }
        for(int b=0;b<3;b++){
            if(left)_mm256_store_ps(out+b*Plane,zero);
            std::memset(out+b*Plane+(copy+left)*8,0,(Pitch-left-copy)*32);
        }
    }
}
void stem(void* opaque,size_t chunk) {
    const auto& j=*static_cast<Work*>(opaque);
    const auto& t=j.input;
    const size_t nx=(j.w+SW-1)/SW;
    const size_t x0=(chunk%nx)*SW,y0=(chunk/nx)*SH;
    const size_t width=std::min(SW,j.w-x0),height=std::min(SH,j.h-y0);
    const size_t iw=j.w*2,ih=j.h*2;
    const size_t left=x0==0,top=y0==0;
    const size_t n=2*width+3, m=2*height+3;
    const size_t copy=std::min(iw+1-2*x0,n)-left;
    const size_t validRows=std::min(ih+1-2*y0,m);
    alignas(64) float input[3*Plane],mid[2*Plane],cat[6*Plane];
    bool flat=!left && !top && copy==n && validRows==m;
    init_patch(j,input,y0,x0,top,left,copy,m,validRows,flat);
    const size_t h=flat ? 1 : height;
    const size_t cols=2*width+4;
    spatial<2,2,1>(input,3,t[1].data,t[2].data,mid,2*h+2,cols,Pitch,Plane);
    // 对第二个卷积，右下端必须填零，不能把越界位置的偏置传入下一层。
    for(size_t b=0;b<2;++b){
        float* plane=mid+b*Plane;
        if(copy+left<n) for(size_t y=0;y<2*h+2;++y)
            _mm256_store_ps(plane+(y*Pitch+2*width+1)*8,_mm256_setzero_ps());
        if(validRows<m) std::memset(plane+(2*h+1)*Pitch*8,0,cols*32);
        for(size_t y=0;y<2*h+2;++y)_mm256_store_ps(plane+(y*Pitch+cols)*8,_mm256_setzero_ps());
    }
    spatial<3,2,1>(mid,2,t[3].data,t[4].data,cat+3*Plane,2*h+1,cols,Pitch,Plane);
    for(size_t b=0;b<3;++b){
        for(size_t y=0;y<2*h+1;++y){
            const auto* src=input+b*Plane+y*Pitch*8;
            auto* dst=cat+b*Plane+y*Pitch*8;
            auto l=_mm256_max_ps(_mm256_load_ps(src),_mm256_load_ps(src+Pitch*8));
            for(size_t i=1;i<=2*width+1;++i){
                auto v=_mm256_max_ps(_mm256_load_ps(src+i*8),_mm256_load_ps(src+(Pitch+i)*8));
                _mm256_store_ps(dst+(i-1)*8,_mm256_max_ps(l,v));
                l=v;
            }
        }
    }
    for(size_t b=0;b<6;++b){
        auto* dst=cat+b*Plane;
        if(top) std::memset(dst,0,(2*width+1)*32);
        if(left)for(size_t y=0;y<2*h+1;++y)_mm256_store_ps(dst+y*Pitch*8,_mm256_setzero_ps());
    }
    auto* out=j.dst+(y0*j.w+x0)*8;
    spatial<3,3,2>(cat,6,t[5].data,t[6].data,out,h,width,j.w,j.w*j.h*8);
    if(flat)for(size_t b=0;b<3;++b){
        float* first=out+b*j.w*j.h*8;
        for(size_t r=1;r<height;++r)std::memcpy(first+r*j.w*8,first,width*32);
    }
}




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

bool validate(Work& job){
    const auto& t=job.input;
    const auto& x=t[0].shape;
    if(x[0]!=1 || x[3]!=3 || x[1]%32 || x[2]%32 || x[1]*x[2]>8388608)return false;
    job.h=x[1]/4; job.w=x[2]/4; job.c=24;
    return t[7].matches(648,1,1) && t[8].matches(24,1,1) && t[9].matches(768,1,1) &&
           t[1].matches(1536,1,1) &&
            t[2].matches(16,1,1) && t[3].matches(1536,1,1) && t[4].matches(24,1,1) &&
            t[5].matches(10368,1,1) && t[6].matches(24,1,1);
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
    return api.KernelContext_ParallelFor(ctx,stem,((job.h+SH-1)/SH)*((job.w+SW-1)/SW),0,&job);
}

struct Op:OrtCustomOp {
    const char* name;
    Kind kind;
    size_t count;
    Op(const char* n,Kind k,size_t num):OrtCustomOp{},name(n),kind(k),count(num){
        version=ORT_API_VERSION;
        GetName=[](const OrtCustomOp* op){return static_cast<const Op*>(op)->name;};
        GetExecutionProviderType=[](const OrtCustomOp*){return "CPUExecutionProvider";};
        GetInputType=[](const OrtCustomOp*,size_t i){return i? ONNX_TENSOR_ELEMENT_DATA_TYPE_FLOAT:ONNX_TENSOR_ELEMENT_DATA_TYPE_UINT8;};
        GetOutputType=[](const OrtCustomOp*,size_t){return ONNX_TENSOR_ELEMENT_DATA_TYPE_FLOAT;};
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
    static Op ops[]={{"Front",Front,10}};
    static std::mutex lock;
    std::lock_guard<std::mutex> guard(lock);
    static Registry registry(api);
    if(!registry.domain) {
        OrtCustomOpDomain* d=nullptr;
        CHECK(api->CreateCustomOpDomain("docling.front19",&d));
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

