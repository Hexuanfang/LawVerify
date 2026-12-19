// SPDX-License-Identifier: MIT
#include <immintrin.h>
#include <omp.h>
#include <cstdint>
#include <algorithm>
#include <cstring>
template<int Width>
void calculate(float* y,const float* x,const float* w,const float* scale,const float* shift, int in,int out,int area,int pos,int relu){
    // 内层每次更新六行的两段像素，使用原始通道次序。
    alignas(64) float rows[32768];
    for(int k=0;k<in;k++){
        auto* src=x+k*area+pos;
        for(int i=0;i<Width;i+=8)_mm256_store_ps(rows+k*Width+i,_mm256_loadu_ps(src+i));
    }
    const auto zero=_mm256_setzero_ps();
    for(int j=0;j<out;j+=6){
        // 最后一组不足六行时重算相邻行，六行共用同一空间区间，不跨线程。
        int m=std::min(j,out-6);
        const auto* kernel=w+(j/6)*in*6;
        for(int u=0;u<Width;u+=16){
            // 每 128 个输入通道独立累加，保持本机原始卷积的部分和边界。
            alignas(64) float partial[6*16];
            for(int base=0;base<in;base+=128){
                __m256 a0=zero,a1=zero,a2=zero,a3=zero,a4=zero,a5=zero;
                __m256 b0=zero,b1=zero,b2=zero,b3=zero,b4=zero,b5=zero;
                for(int k=base;k<std::min(in,base+128);k++){
                    auto p=rows+k*Width+u;
                    auto a=_mm256_load_ps(p),b=_mm256_load_ps(p+8);
                    auto weight=kernel+k*6;
#define ACC(P) {auto v=_mm256_broadcast_ss(weight+P); \
    a##P=_mm256_fmadd_ps(a,v,a##P); \
    b##P=_mm256_fmadd_ps(b,v,b##P); \
    }
                    ACC(0) ACC(1) ACC(2) ACC(3) ACC(4) ACC(5)
#undef ACC
                }
#define ROUND(P) { if(base){a##P=_mm256_add_ps(a##P,_mm256_load_ps(partial+P*16)); \
    b##P=_mm256_add_ps(b##P,_mm256_load_ps(partial+P*16+8)); \
    } }
                ROUND(0) ROUND(1) ROUND(2) ROUND(3) ROUND(4) ROUND(5)
#undef ROUND
                if(base+128<in){
#define CACHE(P) {_mm256_store_ps(partial+P*16,a##P); \
    _mm256_store_ps(partial+P*16+8,b##P); \
    }
                CACHE(0) CACHE(1) CACHE(2) CACHE(3) CACHE(4) CACHE(5)
#undef CACHE
                continue;
                }
#define SAVE(P) { auto v=_mm256_broadcast_ss(scale+m+P); \
    auto t=_mm256_broadcast_ss(shift+m+P); \
    auto a=_mm256_add_ps(_mm256_mul_ps(a##P,v),t); \
    auto b=_mm256_add_ps(_mm256_mul_ps(b##P,v),t); \
    auto q=y+(m+P)*area+pos+u; \
    _mm256_storeu_ps(q,relu?_mm256_max_ps(zero,a):a); \
    _mm256_storeu_ps(q+8,relu?_mm256_max_ps(zero,b):b); \
    }
                SAVE(0) SAVE(1) SAVE(2) SAVE(3) SAVE(4) SAVE(5)
#undef SAVE
            }
        }
    }
}
extern "C" __declspec(dllexport) int point(float* y,const float* x,const float* w,const float* scale,const float* shift, int in,int out,int area,int relu,int width){
    if(!x || !y || !w || !scale || !shift || in<8 || out<8 || in>2048 || out>2048 || area<16 || area>25600 || area%16 || omp_in_parallel() || omp_get_max_threads()!=4)return 1;
    if(width!=16 && width!=32 && width!=64 && width!=128)return 2;
    if(width*in>32768)return 3;
    int count=(area+width-1)/width;
#pragma omp parallel for schedule(static)
    for(int i=0;i<count;i++){
        int offset=i*width;
#define PART(P) if(width>=P && area-offset>=P){calculate<P>(y,x,w,scale,shift,in,out,area,offset,relu);offset+=P;}
        PART(128) else PART(64) else PART(32) else PART(16)
#undef PART
        for(;offset<std::min((i+1)*width,area);offset+=16)calculate<16>(y,x,w,scale,shift,in,out,area,offset,relu);
    }
    return 0;
}
