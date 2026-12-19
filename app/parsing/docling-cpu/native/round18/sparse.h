// SPDX-License-Identifier: MIT
// 每段只保留完整的 24 通道块。分别保留 128 路累加的边界和残差的加法位置。
#pragma once
constexpr size_t Stripe=32;
void sparse(void* opaque,size_t chunk){
    const auto& j=*static_cast<Work*>(opaque);
    const auto& t=j.input;
    const size_t area=j.h*j.w,start=chunk*Stripe;
    const size_t count=std::min(Stripe,area-start);
    const size_t n=(count+3)&~size_t(3);
    const bool gate=j.kind==SparseGate;
    const auto* x=t[0].data+start*8;
    auto* y=j.dst+start*8;
    alignas(64) float in[Stripe*384],out[Stripe*384],values[Stripe*120];
    for(size_t k=0;k<384;k+=8){
        auto gain=gate?_mm256_loadu_ps(t[5].data+k):_mm256_set1_ps(1.f);
        for(size_t u=0;u<count;++u){
            auto v=_mm256_loadu_ps(x+area*k+u*8);
            _mm256_store_ps(in+n*k+8*u,gate?_mm256_mul_ps(v,gain):v);
        }
        for(size_t u=count;u<n;++u)_mm256_store_ps(in+n*k+8*u,_mm256_setzero_ps());
    }
    size_t offset=0;
    for(size_t b=0;b<6;++b){
        const size_t m=gate?(b==1 || b==2?120:96):(b==2?72:48);
        project(in,n,t[1].data+offset*384,t[2].data+offset,nullptr,values,n,384,m,n);
        activate(values,values,n*m);
        const auto* residual=b?out:(gate?nullptr:in);
        project<true>(values,n,t[3].data+offset*384,t[4].data,residual,out,n,m,384,n,m,b==5);
        offset+=m;
    }
    for(size_t k=0;k<384;k+=8){
        for(size_t u=0;u<count;++u){
            auto v=_mm256_load_ps(out+k*n+8*u);
            if(gate)v=_mm256_add_ps(_mm256_load_ps(in+k*n+8*u),v);
            _mm256_storeu_ps(y+k*area+8*u,v);
        }
    }
}
