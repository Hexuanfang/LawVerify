// SPDX-License-Identifier: MIT
// 用输入通道块、核行、核列、输入通道、输出通道顺序存储权重。
// 一次计算 4 个空间位置。每组 8 个输入通道单独累加后与前一组相加。
#pragma once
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
    for(size_t b=0;b<3;++b){
        const auto* base=t[0].data+((b*ih+2*y0+top-1)*iw+2*x0+left-1)*8;
        float* plane=input+b*Plane;
        for(size_t r=0;r<m;++r){
            auto* dst=plane+r*Pitch*8;
            if(r<top || r>=validRows){std::memset(dst,0,Pitch*32);continue;}
            const auto* row=base+(r-top)*iw*8;
            if(left) _mm256_store_ps(dst,_mm256_setzero_ps());
            std::memcpy(dst+left*8,row,copy*32);
            std::memset(dst+(left+copy)*8,0,(Pitch-left-copy)*32);
            if(flat && std::memcmp(row,base,n*32)!=0) flat=false;
        }
    }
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
