// SPDX-License-Identifier: MIT
// 按输出分块。门控后直接供深度卷积读取。每个块只回写最后的 24 个通道。
#pragma once
constexpr size_t FW=64,FH=12,FP=FW+6;

void filter(void* opaque,size_t chunk){
    const auto& j=*static_cast<Work*>(opaque);
    const auto& t=j.input;
    const bool merge=j.kind==MergeFilter;
    const size_t nx=(j.w+FW-1)/FW;
    const size_t y0=(chunk/nx)*FH,x0=(chunk%nx)*FW;
    const size_t h=std::min(FH,j.h-y0),w=std::min(FW,j.w-x0);
    const size_t left=x0==0?3:0,end=w+6-(x0+w==j.w?3:0);
    const size_t s=j.h*j.w;
    alignas(64) float stripe[FP*(FH+6)*8],tmp[FW*FH*96];
    alignas(64) static const float zero[24]={};
    for(size_t b=0;b<12;b++){
        const auto gain=merge?_mm256_loadu_ps(t[4].data+b*8):_mm256_setzero_ps();
        for(size_t r=0;r<h+6;++r){
            auto* dst=stripe+r*FP*8;
            if(y0+r<3 || y0+r>=j.h+3){std::memset(dst,0,(w+6)*32);continue;}
            const size_t y=y0+r-3;
            const auto* src=t[0].data+(b*s+y*j.w)*8;
            if(left)std::memset(dst,0,96);
            if(end<w+6)std::memset(dst+end*8,0,96);
            if(merge){
                const auto* up=t[5].data+(b*s/4+y/2*(j.w/2))*8;
                for(size_t u=left;u<end;++u){
                    size_t x=x0+u-3;
                    auto value=gated(_mm256_loadu_ps(src+x*8),gain);
                    _mm256_store_ps(dst+u*8,_mm256_add_ps(value,_mm256_loadu_ps(up+(x/2)*8)));
                }
            }else std::memcpy(dst+left*8,src+(x0+left-3)*8,(end-left)*32);
        }
        auto bias=_mm256_loadu_ps(t[2].data+b*8);
        const auto* kernel=t[1].data+b*49*8;
        for(size_t r=0;r<h;++r){
            float* row=tmp+(b*h+r)*w*8;
            for(size_t u=0;u<w;u+=8){
                // 尾部只剩四列时复用前四列的输入，不读取块外数据。
                const size_t right=u+8<=w?4:0;
                auto z=_mm256_setzero_ps();
                __m256 a0=z,a1=z,a2=z,a3=z,a4=z,a5=z,a6=z,a7=z;
                for(size_t i=0;i<7;++i){
                    auto* src=stripe+((r+i)*FP+u)*8;
                    for(size_t k=0;k<7;++k){
                        auto v=_mm256_loadu_ps(kernel+(i*7+k)*8);
#define F(P) a##P=_mm256_fmadd_ps(v,_mm256_load_ps(src+(k+((P)<4?(P):right+((P)-4)))*8),a##P);
                        F(0) F(1) F(2) F(3) F(4) F(5) F(6) F(7)
#undef F
                    }
                }
#define S(P) _mm256_store_ps(row+(u+P)*8,_mm256_add_ps(a##P,bias));
                S(0) S(1) S(2) S(3) if(right){S(4) S(5) S(6) S(7)}
#undef S
            }
        }
    }
    for(size_t r=0;r<h;++r){
        auto* dst=j.dst+((y0+r)*j.w+x0)*8;
        project(tmp+r*w*8,w*h,t[3].data,zero,nullptr,dst,s,96,24,w);
    }
}
