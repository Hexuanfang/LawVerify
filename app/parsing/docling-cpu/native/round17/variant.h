// SPDX-License-Identifier: MIT
// FP32 系数与运算顺序依据 Microsoft ONNX Runtime MLAS (MIT)，见 ../round15/LICENSE-ORT.txt。
// upstream: onnxruntime/core/mlas/lib/erf.cpp, amd64/ErfKernelFma3.asm, gelu.cpp
#pragma once
#include <immintrin.h>

inline __m256 splat(float v) { return _mm256_set1_ps(v); }

struct Quad {__m256 a,b,c,d;};
inline Quad eval(Quad x,Quad p,float coeff){
    const auto v=splat(coeff);
    return {_mm256_fmadd_ps(x.a,p.a,v),_mm256_fmadd_ps(x.b,p.b,v),
            _mm256_fmadd_ps(x.c,p.c,v),_mm256_fmadd_ps(x.d,p.d,v)};
}
template<size_t N>
inline Quad poly4(Quad x,const float (&a)[N]){
    auto z=splat(a[0]);Quad p{z,z,z,z};
    for(size_t i=1;i<N;++i)p=eval(x,p,a[i]);
    return p;
}
#define FOUR(f) Quad{f(a),f(b),f(c),f(d)}
inline void activate(const float* src,float* dst,size_t n) {
    constexpr float small[]={-5.99104969e-4f,4.99339588e-3f,-2.67667342e-2f,1.12818025e-1f,-3.76124859e-1f,1.28379151e-1f};
    constexpr float large[]={1.72948930e-5f,-3.83208680e-4f,3.88393435e-3f,-2.42545605e-2f,1.06777847e-1f,6.34846687e-1f,1.28717512e-1f};
    constexpr float exponent[]={1.38319808e-3f,8.37550033e-3f,4.16689515e-2f,1.66664466e-1f,4.99999851e-1f,1.f,1.f};
    for(size_t i=0;i<n;i+=32){
        Quad x{_mm256_loadu_ps(src+i),_mm256_loadu_ps(src+i+8),_mm256_loadu_ps(src+i+16),_mm256_loadu_ps(src+i+24)};
#define U(k) _mm256_min_ps(splat(3.925f),_mm256_andnot_ps(splat(-0.f),_mm256_mul_ps(x.k,splat(0.7071067811865475244f))))
        Quad u=FOUR(U);
#define SQ(k) _mm256_mul_ps(u.k,u.k)
        Quad low=poly4(FOUR(SQ),small);
        Quad high=poly4(u,large);
#define NEG(k) _mm256_xor_ps(_mm256_fmadd_ps(high.k,u.k,u.k),splat(-0.f))
        Quad neg=FOUR(NEG);
        auto shift=splat(12582912.f);
#define R(k) _mm256_sub_ps(_mm256_fmadd_ps(neg.k,splat(1.44269504088896341f),shift),shift)
        Quad r=FOUR(R);
#define V(k) _mm256_fmadd_ps(r.k,splat(-1.42860677e-6f),_mm256_fmadd_ps(r.k,splat(-6.93145752e-1f),neg.k))
        Quad ex=poly4(FOUR(V),exponent);
#define FINISH(k,j) {auto pow2=_mm256_slli_epi32(_mm256_add_epi32(_mm256_cvttps_epi32(r.k),_mm256_set1_epi32(127)),23); \
        auto hi=_mm256_sub_ps(splat(1.f),_mm256_mul_ps(ex.k,_mm256_castsi256_ps(pow2))); \
        auto lo=_mm256_fmadd_ps(low.k,u.k,u.k); \
        auto big=_mm256_cmp_ps(u.k,splat(0.921875f),_CMP_GT_OQ); \
        auto erf=_mm256_or_ps(_mm256_blendv_ps(lo,hi,big),_mm256_and_ps(x.k,splat(-0.f))); \
        _mm256_storeu_ps(dst+i+8*j,_mm256_mul_ps(_mm256_mul_ps(x.k,splat(0.5f)),_mm256_add_ps(erf,splat(1.f))));}
        FINISH(a,0) FINISH(b,1) FINISH(c,2) FINISH(d,3)
#undef FINISH
#undef U
#undef SQ
#undef NEG
#undef R
#undef V
    }
}
#undef FOUR
